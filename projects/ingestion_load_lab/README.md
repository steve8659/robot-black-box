# Telemetry Ingestion Load Lab

This load lab tests how a FastAPI and PostgreSQL ingestion service handles concurrent robot telemetry uploads, identical retries, and conflicting writes.

The PostgreSQL `COPY` ingestion rewrite lowered median HTTP p95 from **14.23 s to 6.64 s** at 200 concurrent clients in ten trials per version. Across 6,000 requests per version, timeouts fell from **455 to 0**, and responses matching the expected status and body rose from **18.04 to 36.27 per second** at the median. All **960** sampled storage replays matched their fixtures. [Complete ten-trial results](copy-ten-trial-results.json)

![Matched local load trials compare latency and throughput for three API worker and pool configurations, followed by storage audit totals.](../../docs/demos/02_Telemetry_Ingestion_Load.gif)

[Watch the full ingestion benchmark](../../docs/demos/02_Telemetry_Ingestion_Load_Demo.mp4)

## Skills demonstrated

- **API contract testing** — Require one HTTP 201 per unique recording, HTTP 200 for equivalent replays, and HTTP 409 for altered data with the same identity.
- **Concurrent I/O** — Interleave requests across distinct run IDs with a bounded worker pool and reverse the sample order for alternating deliveries.
- **Data integrity verification** — Inspect the persisted run listing and compare the full replay against the original fixture, including timestamps and values.
- **Performance measurement** — Sweep 10, 50, and 200 loopback clients. Report throughput and p50, p95, and p99 latency overall and by operation.

## Quickstart

From the repository root with Python 3.12+, Docker Compose, and the simulator dependency installed, start a dedicated database and API.

```sh
python -m pip install '.[simulation]'
docker compose -p rbb-load-lab up --build --wait
```

Run the short-recording sweep with one command.

```sh
python -m projects.ingestion_load_lab.benchmark --label local --output short.json
```

Use `--concurrency 200 --samples 600 --writes 600 --warmup 100 --trials 10` for the full-recording comparison at 200 clients. Use `--concurrency 2 --writes 20 --trials 1 --warmup 2` for a quick CI-sized run. The client connects to `127.0.0.1` and uses one persistent HTTP connection per worker. With `--output`, the harness atomically saves each completed trial and sets `complete` when the full sweep ends.

## Architecture

```mermaid
sequenceDiagram
  participant H as Load harness
  participant A as FastAPI
  participant P as PostgreSQL
  H->>A: Seed existing run IDs before timing
  A->>P: Commit originals
  H->>A: Concurrent creates, retries, conflicts
  A->>P: Insert or compare the recorded content
  P-->>A: Committed result or existing row
  A-->>H: 201 create / 200 repeat / 409 conflict
  H->>A: Replay sampled written and seeded runs after timing
  A->>P: Read their stored samples
  A-->>H: Compare against the fixture
```

## Run the contract smoke test

From the repository root, start the local stack and run the lab with Python 3.12 or newer.

```sh
docker compose -p rbb-load-lab up --build --wait
python -m pip install '.[simulation]'
python -m projects.ingestion_load_lab.load_lab
```

The default run creates four recordings from a seeded MuJoCo fixture. Four concurrent workers send four deliveries per recording. The expected outcome is four `201` responses and twelve `200` responses, followed by four `409` responses for altered telemetry. The lab checks all 2,400 stored samples through the replay endpoint. A failed contract produces a nonzero exit code and lists the affected recordings. Use the larger benchmark for latency and capacity comparisons.

In a local FastAPI and PostgreSQL run, the default workload verified all 2,400 samples with zero contract violations. An eight-worker run verified all 4,800 samples across 48 deliveries and eight conflicting writes.

The client connects only to `127.0.0.1`. Use `--port` for a different local API port and `--runs`, `--deliveries`, or `--workers` to change the bounded workload. Each invocation generates a fresh run ID prefix. Keep the Compose project name shown above for a dedicated test database.

Clean up the dedicated stack when finished.

```sh
docker compose -p rbb-load-lab down -v
```

## Results

The original storage path sent one SQL insert per sample via `executemany`. A separate baseline profile of 75 direct 600-sample writes spent 2.48 of 3.09 seconds in that call. The revised path streams new samples through PostgreSQL `COPY` inside the same transaction as the run record. Existing run IDs can return or reject an equivalent or conflicting payload after a read. A guarded insert still resolves races on IDs that are new to multiple clients.

The ten-trial comparison uses the published pre-rewrite checkout `09c1ac8` and the revised checkout `63cd951`. Both ran one Uvicorn worker with a four-connection pool against a new database on the same PostgreSQL 16.2 server. The baseline completed first. Each trial used 100 warm-up requests and 600 timed requests carrying 600 telemetry samples each. The comparison measures both bulk insertion and the revised retry path.

| 200-client metric | Before | After |
| --- | ---: | ---: |
| Median trial HTTP p95 | 14.23 s | 6.64 s |
| Median trial attempted requests/s | 19.23 | 36.27 |
| Median trial contract-valid responses/s | 18.04 | 36.27 |
| Socket timeouts | 455 / 6,000 | 0 / 6,000 |
| Exact replay spot checks | 480 / 480 | 480 / 480 |

Timed-out requests remain in the latency and attempted-throughput figures. The 6.64-second p95 describes this saturated single-worker workload. [Environment and every trial](copy-ten-trial-results.json)

### Earlier two-trial workload sweeps

The short workload below measured 24,000 writes across both configurations. Each cell is the median of two trials at that concurrency, each with 2,000 measured requests. The client, API, and PostgreSQL shared one Linux host with nine CPUs visible to the client, one Uvicorn worker, PostgreSQL 16.2, and a four-connection API pool. All 24,000 responses and 576 stored sample replays matched the expected contract. [Raw 20-sample results](results-20-samples.json)

| Concurrent clients | Baseline req/s | Optimized req/s | Baseline p95 (ms) | Optimized p95 (ms) |
| ---: | ---: | ---: | ---: | ---: |
| 10 | 154.28 | 223.75 | 122.29 | 78.49 |
| 50 | 167.96 | 205.80 | 437.24 | 340.00 |
| 200 | 171.75 | 203.49 | 1,486.08 | 1,201.41 |

At 200 clients, the optimized API delivered less throughput than at 10 clients and approximately 15 times the p95 latency. It continued returning correct responses at that level. The remaining problem in this workload is saturation under concurrency, visible as queueing delay despite successful requests.

The full-recording workload measured another 7,200 requests using all 600 samples. Each row compares two 600-request trials per version. All 60 baseline socket timeouts occurred at 200 concurrent clients. The revised service returned the expected status and body for all 3,600 requests. The 576 replay audits matched their fixtures across both versions. [Raw 600-sample results](results-600-samples.json)

| Concurrent clients | Baseline req/s | Optimized req/s | Baseline p95 (s) | Optimized p95 (s) | Baseline timeouts | Optimized timeouts |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 10 | 19.12 | 43.51 | 1.09 | 0.39 | 0 / 1,200 | 0 / 1,200 |
| 50 | 19.52 | 38.98 | 3.32 | 1.66 | 0 / 1,200 | 0 / 1,200 |
| 200 | 20.23 | 39.32 | 14.40 | 6.75 | 60 / 1,200 | 0 / 1,200 |

The 200-client test exposed client timeouts in both baseline trials. The revision eliminated them in both optimized trials and nearly doubled attempted throughput. A 6.75-second p95 at that tier still reflects heavy queuing on the measured host.

A follow-up found API CPU pressure and measurable pool waits. A second controlled sweep enabled **two API processes with three connections each**. Against one process with four connections in the same sweep at 200 clients, median p95 moved from **6.390 s to 5.079 s**, and throughput moved from **38.01 to 50.72 requests/s**. All 3,600 responses and 288 audited replays were correct. Connection waits remained visible. [Tuning method and results](WORKER_TUNING.md)

Enable the tuned profile with `APP_WORKERS=2 APP_DB_POOL_SIZE=3 docker compose -p rbb-load-lab up --build --wait`. One API process with four connections is the default for small hosts. [Original bottleneck diagnosis](BOTTLENECK.md)

![Before-and-after throughput and p95 latency at 10, 50, and 200 clients for both 20-reading and 600-reading requests.](benchmark-results.png)

## Design decisions

- **Stable workload.** A seeded MuJoCo trace supplies the fixture. Half of measured requests create unique run IDs, 45% send equivalent deliveries (with sample order changed on alternate retries), and 5% send an altered value. IDs for retry and conflict traffic are seeded before timing, so write order cannot change the expected response.
- **Separate correctness checks.** Every measured write is checked against its expected status and response body. After each trial, the harness reads all 32 seeded runs and a deterministic sample of up to 16 new runs and compares every sample against the original fixture. An unexpected response or replay mismatch makes the benchmark exit nonzero.
- **Timing boundary.** The client reports nearest-rank p50, p95, and p99 HTTP latency, including the response body, and attempted requests per second for the measured phase. Record preparation, seeding, warmup, and replay reads are outside that phase. The measured duration spans all worker requests and their response validation. A 15-second client socket timeout is counted as an unsuccessful response and contributes its elapsed time to latency. Determining whether a timed-out write committed requires a follow-up read after the server has finished handling it.

## Limitations

The client, API, and database share one host. Clients issue a new request after the preceding response completes, and p99 is sensitive to outliers in a 600-request trial. Capacity for a production network requires measurements on that deployment.

## What I'd do next

Try bounded admission with a fixed database connection budget and measure p95, throughput, and rejected requests under sustained load.

## Reproduce the before-and-after comparison

Use the same host, dependency versions, server worker count, and PostgreSQL settings for both versions. The baseline was the public repository at commit `09c1ac8`. The client came from the current checkout in both cases.

```sh
git worktree add --detach ../rbb-baseline 09c1ac8
docker compose -f ../rbb-baseline/compose.yml -p rbb-before up --build --wait
python -m projects.ingestion_load_lab.benchmark --label baseline --output baseline-short.json
python -m projects.ingestion_load_lab.benchmark --label baseline --samples 600 --writes 600 --warmup 100 --output baseline-full.json
docker compose -f ../rbb-baseline/compose.yml -p rbb-before down
docker compose -p rbb-after up --build --wait
python -m projects.ingestion_load_lab.benchmark --label optimized --output optimized-short.json
python -m projects.ingestion_load_lab.benchmark --label optimized --samples 600 --writes 600 --warmup 100 --output optimized-full.json
docker compose -p rbb-after down
```

These Compose commands are a convenient reproduction path. The published measurements use one local Uvicorn process at a time and an isolated database for each sweep. For a balanced repeat, alternate which configuration runs first and use a new database for each sweep.
