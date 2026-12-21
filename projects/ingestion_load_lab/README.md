# Telemetry Ingestion Load Lab

Measure whether a real FastAPI and PostgreSQL telemetry service accepts concurrent copies of a recording exactly once and preserves the correct data after a conflicting write.

## Skills demonstrated

- **API contract testing** — Require one HTTP 201 per unique recording, HTTP 200 for equivalent replays, and HTTP 409 for altered data with the same identity.
- **Concurrent I/O** — Interleave requests across distinct run IDs with a bounded worker pool and reverse the sample order for alternating deliveries.
- **Data integrity verification** — Inspect the persisted run listing and compare the full replay against the original fixture, including timestamps and values.
- **Performance measurement** — Report client-observed p50 and p95 latency, request rate, and status counts for the delivery and conflict phases.

## Run the demo

From the repository root, start the local stack and run the lab with Python 3.12 or newer.

```sh
docker compose -p rbb-load-lab up --build --wait
python -m pip install '.[simulation]'
python -m projects.ingestion_load_lab.load_lab
```

The default run creates four recordings from a seeded MuJoCo fixture. Four concurrent workers send four deliveries per recording. The expected outcome is four `201` responses and twelve `200` responses, followed by four `409` responses for altered telemetry. The lab checks all 2,400 stored samples through the replay endpoint. A failed contract produces a nonzero exit code and lists the affected recordings.

In a local FastAPI and PostgreSQL run, the default workload verified all 2,400 samples with zero contract violations. An eight-worker run verified all 4,800 samples across 48 deliveries and eight conflicting writes.

The client connects only to `127.0.0.1`. Use `--port` for a different local API port and `--runs`, `--deliveries`, or `--workers` to change the bounded workload. Each invocation generates a fresh run ID prefix. Keep the Compose project name shown above for a dedicated test database.

Clean up the dedicated stack when finished.

```sh
docker compose -p rbb-load-lab down -v
```

## Interpret the measurements

The report uses nearest-rank percentiles on client-observed HTTP durations, including opening the loopback connection and reading the response body. Throughput is the number of requests divided by wall-clock phase duration. Contract verification reads occur after both write phases and are excluded from the latency figures. Results depend on the machine, database state, and workload options. This lab demonstrates a repeatable local contract under concurrency, with latency measurements for that environment.
