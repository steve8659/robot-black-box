# Ingestion tuning at 200 clients

The tuned profile runs two API processes with three PostgreSQL connections each. Against one process with four connections in the same sweep, it reduced median HTTP p95 by **20.5%**, from **6.390 s to 5.079 s**, and increased median throughput by **33.4%**, from **38.01 to 50.72 requests/s**. All 3,600 responses and 288 sampled database replays matched the expected contract. There were zero timeouts.

| API processes × max DB connections per process | Median requests/s | Median HTTP p95 | Individual HTTP p95 | Median mean wait per queued checkout | Median API CPU cores |
| --- | ---: | ---: | --- | ---: | ---: |
| 1 × 4, baseline | 38.01 | 6.390 s | 5.980 s, 6.800 s | 509 ms | 1.02 |
| 2 × 3, tuned profile | 50.72 | 5.079 s | 4.582 s, 5.577 s | 549 ms | 1.47 |
| 2 × 4, larger pool | 39.75 | 6.610 s | 5.087 s, 8.133 s | 476 ms | 1.19 |

Each trial used 200 clients, 100 warm-up requests, and 600 measured requests carrying 600 readings each. The measured workload included 300 new writes, 270 retries, and 30 conflicts per trial. Trials used fresh databases under one local PostgreSQL 16.2 instance and ran in mirrored order with the same fixture. The shared host exposed nine CPUs and used the loopback interface, with API request metrics disabled. Both tuned trials had lower p95 than either baseline trial. The wider pool reduced connection wait and showed much larger between-trial p95 variation. [Six recorded trial observations](worker-tuning-observations.json)

The measured improvement applies to this workload and host. Connection waits remained visible with two processes. The JSON retains the measured fields independently recorded in the terminal audit. The fuller per-lane and I/O report was lost in a workspace reset. A fresh run of the harness records the complete report for that run.

## Enable the tuned profile

One API process with four connections is the Compose default for small machines. Set these variables on a host with CPU and database headroom.

```sh
APP_WORKERS=2 APP_DB_POOL_SIZE=3 docker compose up --build --wait
```

The API uses up to six database connections under this profile. The queue, summary, and metrics services have independent connections. The platform stack aggregates Prometheus request counters and latency histograms across API processes, with a fresh metrics directory on container restart.

## Repeat the tuning sweep

The harness creates and stops a disposable PostgreSQL cluster and runs the production API and storage code with added pool sampling. Run it from the repository root on Linux with Python 3.12 or later and local PostgreSQL binaries.

```sh
python -m pip install '.[simulation]' psutil
python -m projects.ingestion_load_lab.diagnose_pool \
  --postgres-bin /usr/lib/postgresql/16/bin \
  --configuration 1x4 --configuration 2x3 --configuration 2x4 \
  --output fresh-worker-tuning-results.json
```

Omit `--configuration` to run the earlier diagnostic settings. Repeat on the target VM with its normal metrics and queue activity to size that deployment.
