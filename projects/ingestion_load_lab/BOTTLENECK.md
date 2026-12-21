# What limits ingestion at 200 clients?

The follow-up shows two contributors. API process CPU stayed near one full core with a single server process, and database connection checkout also added queueing. Increasing only the pool reduced checkout wait. Adding an API process with the same total connection budget raised throughput even though checkout wait increased. The next experiment is to size both controls together under a fixed PostgreSQL connection budget.

## Measured comparison

Each configuration ran twice on the same shared Linux host, in the order 1×4, 2×2, 1×8, 1×8, 2×2, 1×4. Every trial used 200 clients and 600 measured requests carrying 600 readings each. Half of the requests created a recording, 45% retried an equivalent recording, and 5% submitted a conflicting payload. The optimized storage code, request mix, and database version were held constant. All 3,600 replies and 288 sampled database replays matched the expected contract.

| API processes × max DB connections per process | Requests/s | HTTP p95 | Mean wait per queued DB checkout | API CPU cores | PostgreSQL CPU cores |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 × 4, current configuration | 33.30 | 7.24 s | 507 ms | 1.00 | 0.41 |
| 2 × 2, same total connection budget | 54.76 | 5.50 s | 779 ms | 1.55 | 0.48 |
| 1 × 8, wider connection pool | 44.12 | 5.64 s | 299 ms | 1.05 | 0.42 |

Each value is the median of two trials. The 2×2 trials ranged from 46.47 to 63.04 requests/s. Treat the result as a sizing signal from a shared host. The client, API, and database competed for resources. Nine logical CPUs were visible to the client, and the runtime did not expose a readable CPU quota. [Raw diagnostic counters](bottleneck-results.json)

CPU cores here mean user plus system CPU seconds across a process tree divided by elapsed seconds during the measured writes. Checkout wait is the pool's cumulative wait milliseconds divided by the number of queued checkouts. It is separate from HTTP p95 and excludes checkouts that acquired a connection immediately. PostgreSQL block-read timing stayed below 1 ms per trial. This counter does not measure WAL sync time, so the experiment does not rule out every storage-related delay.

## Design decision and next test

The checked-in Compose configuration uses 1×4. Doubling only the pool lowered median checkout wait by roughly 41%. The equal-budget 2×2 result increased API CPU use and median throughput while worsening pool wait, consistent with limited per-process CPU capacity alongside pool contention. On the target VM, repeat the comparison with two API processes at several fixed total connection budgets. Then test a bounded ingest concurrency limit against an explicit latency objective and report the added rejection rate alongside p95. Instrument PostgreSQL WAL sync separately if storage attribution becomes important.

## Reproduce locally

Run this from the repository root on Linux as a normal user with Python 3.12+ and local PostgreSQL binaries. The diagnostic creates and stops its own disposable cluster. Both the server and the load client use loopback. The harness uses the production API and storage code with an instrumented pool in the benchmark subprocesses only.

```sh
python -m pip install '.[simulation]' psutil
python -m projects.ingestion_load_lab.diagnose_pool \
  --postgres-bin /usr/lib/postgresql/16/bin \
  --output bottleneck-results.json
```
