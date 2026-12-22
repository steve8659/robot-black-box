# Robot Black Box

[![Robot Black Box CI](https://github.com/steve8659/robot-black-box/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/steve8659/robot-black-box/actions/workflows/ci.yml)
![Python 3.12 or later](https://img.shields.io/badge/Python-3.12%2B-blue)

Robot Black Box records what a simulated rover was doing when something went wrong. Open the browser replay to compare the rover's movement with the sensor readings it actually received.

[![Preview of the 30-second demo showing a simulated rover during an IMU dropout](docs/demos/Robot_Black_Box_30_Second_Poster.jpg)](docs/demos/Robot_Black_Box_30_Second_Demo.mp4)

[Watch the 30-second demo](docs/demos/Robot_Black_Box_30_Second_Demo.mp4) · [Editable Remotion source](projects/portfolio_demo/)

## Open on Windows

Download `Robot_Black_Box_Windows.zip` from a successful [GitHub build](https://github.com/steve8659/robot-black-box/actions/workflows/ci.yml?query=branch%3Amain). Extract the ZIP and double-click **Start Robot Black Box.exe**. The launcher opens the video and saved replay in your browser without setup. It also has buttons to run a fresh simulation and open Remotion Studio. Those buttons use Docker Desktop and Node.js LTS, respectively. [Windows launcher guide](tools/launcher/)

## Portfolio projects

1. [Simulation Job Queue](projects/simulation_queue/) · **Backend and platform engineering**. Workers renew active simulation leases and reconnect after PostgreSQL restarts. The database accepts a result only from the worker with the current reservation.
2. [Telemetry Ingestion Load Lab](projects/ingestion_load_lab/) · **Backend performance**. Ten alternating pairs at 200 clients measure PostgreSQL COPY ingestion, timeout rates, retry behavior, and exact playback.
3. [Telemetry Fault Benchmark](projects/telemetry_validation/) · **Robotics observability**. The fault detector replays saved ROS1 IMU and odometry messages with their sequence numbers and recorded clocks.
4. [Rover Localization Under Sensor Loss](projects/localization_lab/) · **Robotics state estimation**. Matched MuJoCo runs measure encoder and gyro localization through position-fix outages and low-traction turns.
5. [Grounded Incident Summaries](projects/incident_summaries/) · **Applied AI engineering**. Ask what happened in a robot recording using everyday language. Answers link to the readings behind each claim so you can check them.

The [captioned video demos](docs/demos/) show each project in about two minutes. The [engineering walkthrough](docs/engineering-walkthrough.md) covers the queue, ingestion, and applied AI design decisions. Read the [queue claim decision](docs/adr/0001-skip-locked.md), the [outbox decision](docs/adr/0002-transactional-outbox.md), or the [lost-response postmortem](docs/postmortems/lost-response.md) for details about failure recovery.

## Run the simulation platform

Start PostgreSQL, the telemetry API, two independent simulation workers, and Prometheus from the repository root.

```sh
docker compose -f compose.yml -f compose.platform.yml up --build --wait --scale worker=2
```

Run a simulation through the queue, then open the [replay](http://127.0.0.1:8000/) and choose `portfolio-rover` once it appears.

```sh
docker compose -f compose.yml -f compose.platform.yml exec worker python -m projects.simulation_queue.postgres_queue submit portfolio-rover --seed 42 --drop-imu
```

Workers share a PostgreSQL queue. If one stops after claiming work, another can reclaim it after the lease expires. PostgreSQL accepts one result for a job. The accepted recording goes into a durable delivery queue and is sent to the telemetry API. The API accepts equivalent retries and rejects changed recordings that reuse the same ID.

After telemetry delivery is acknowledged, the incident-summary worker checks the recording and stores a cited summary for replay. Open **Cited readings** in the explorer to jump to the observations behind a claim. The stack runs with the rule template by default. An optional private model can select and order findings, and its output must pass the same validator before publication. [Incident summaries and evaluation](projects/incident_summaries/)

```mermaid
flowchart TB
    A[Submit simulation] --> B[PostgreSQL job queue]
    B --> C[MuJoCo workers]
    C --> D[Accepted result and delivery record]
    D --> E[Telemetry API]
    E --> F[Replay]
    H[Prometheus] -->|Scrape| G[Queue metrics exporter]
    G -->|Read| B
    H -->|Scrape| E
```

The Terraform deployment configuration targets an existing Ubuntu VM. Release verification submits a synthetic simulation and confirms the cited replay before marking the release current. The queue and verification were exercised locally. [Deployment guide](infra/README.md)

## Try the interactive incident replay

1. Download the [offline HTML demo](Robot_Black_Box_Demo.html) using GitHub's **Download raw file** button and open it in a browser. Select `run-002`.
2. Select **Inspect IMU dropout**. At **4.000 s**, the timeline has no IMU reading and the overhead replay still shows the rover.
3. Select `run-001` to compare the healthy run. It follows the same route with the same seed and retains all 120 IMU readings.

The overhead replay draws a synthetic frame from the recorded MuJoCo pose at the selected timestamp. The browser scans that frame's pixels for the rover's colored marker and draws a bounding box and centroid around the detection. This demonstrates pixel-based localization and synchronization across telemetry channels in a controlled scene. The camera view depends on recorded simulator pose and uses a known marker under fixed rendering conditions.

![Robot Black Box shows the 15-reading IMU gap and the rover marker at 4.000 seconds.](docs/incident-replay.png)

## Architecture

```mermaid
flowchart LR
    A[MuJoCo] --> B[Recorded samples]
    B --> C[PostgreSQL and FastAPI]
    B --> D[Offline HTML bundle]
    C --> E[Browser replay]
    D --> E
    E --> F[IMU timeline]
    E --> G[Overhead frame and marker detection]
```

## Start the demo

To rebuild the HTML demo, use the command under [Reproduce the run](#reproduce-the-run). GitHub Actions also builds it as the `Robot_Black_Box_Demo` workflow artifact.

For the full API and database stack, use Docker and Compose from the repository root.


```sh
docker compose up --build --wait
```

Open [the run explorer](http://127.0.0.1:8000/) or [the API documentation](http://127.0.0.1:8000/docs). Compose generates the recordings at build time and imports them at startup. PostgreSQL uses a named volume and is reachable only within the Compose network.

On a trusted local network, set `APP_BIND=0.0.0.0` and `ENABLE_INGEST=false` before starting Compose to open the explorer from another device. On your phone, visit the computer’s LAN address on port 8000. For a public deployment, keep ingestion disabled and put the app behind an HTTPS reverse proxy.

## Reproduce the run

Install Python 3.12 or later. To use the generator with a smaller setup, run the following from a checkout.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install '.[simulation,ros,test]'
python -m robot_black_box.simulator --output-dir recordings
```

On Windows PowerShell, activate the environment with `.venv\Scripts\Activate.ps1`. Both runs use the same differential-drive rover, route, and seed. The simulation runs on CPU with no graphics window.

| Recording | Duration | Received readings | IMU readings |
| --- | ---: | ---: | ---: |
| `run-001` | 12 s | 600 | 120 |
| `run-002` | 12 s | 585 | 105 |

All five channels sample every 100 ms. The second run suppresses 15 IMU packets from 4.0 s through 5.4 s and resumes at 5.5 s. All retained readings match the healthy run. Each reading records a sample time and a simulated arrival time 8 ms later. The evaluator’s fault manifest is generated in `recordings/evaluator/` and excluded from the API and the offline demo.

To generate a single HTML file with both runs embedded, run the following and open the resulting file in a browser.

```sh
python -m scripts.build_offline_demo Robot_Black_Box_Demo.html
```

## Inspect or upload telemetry

| Method | Endpoint | Result |
| --- | --- | --- |
| GET | `/api/runs` | List run summaries |
| GET | `/api/runs/{run_id}` | Get duration, channels, and sample count |
| GET | `/api/runs/{run_id}/samples` | Replay readings ordered by sample time |
| POST | `/api/runs` | Upload a version 1 recording |
| GET | `/api/health` | Check the database connection |

The samples endpoint accepts a channel and half-open nanosecond bounds, `[start_ns, end_ns)`. This example returns the last IMU reading before the gap, then the first reading after it.

```sh
curl 'http://127.0.0.1:8000/api/runs/run-002/samples?channel=imu&start_ns=3900000000&end_ns=5600000000'
```

The first upload of a new run ID returns `201`. Repeating equivalent telemetry returns `200` and keeps a single record. Reusing an ID with different telemetry returns `409`.

## Replay in ROS 2

```sh
python -m robot_black_box.ros_export recordings/run-002.json bags/run-002
ros2 bag info bags/run-002
ros2 bag play bags/run-002
```

Use ROS 2 Jazzy with the [MCAP storage plugin](https://mcap.dev/guides/getting-started/ros-2). GitHub Actions includes a job that opens the generated bag in Jazzy and checks playback.

## Run the tests

GitHub Actions runs Ruff, strict type checks for the core telemetry modules, unit tests, PostgreSQL integration, and end-to-end checks as separate jobs. The [security policy](SECURITY.md) describes dependency audits, CodeQL, and container scanning.

```sh
python -m pytest tests projects
node --test tests/vision.test.mjs
```

Set `TEST_DATABASE_URL` to a PostgreSQL test database to include the API integration tests. They use a temporary schema and cover duplicate ingestion, time-window boundaries, and invalid inputs. The Python tests also verify the matched simulator runs and decode the MCAP messages. The Node tests verify that the detector reads its location from frame pixels.

The roadmap includes physical sensor simulation, a C++ analyzer, and comparison against recordings from a real robot.

The vision replay was inspired by the computer-vision segment in [Jackk.flick’s reel](https://www.facebook.com/reel/1481121640188785/).

## Monitor the platform

Open [Prometheus](http://127.0.0.1:9090/) on the host running Compose. The API emits structured JSON events for ingest and server errors. Workers log the job ID and attempt so recovery and delivery can be traced separately.

| Signal | PromQL |
| --- | --- |
| Waiting jobs | `robot_black_box_queue_jobs{state="queued"}` |
| Simulation retries over five minutes | `increase(robot_black_box_queue_simulation_retries_total[5m])` |
| Delivery attempts that stopped retrying | `robot_black_box_queue_deliveries{state="dead"}` |
| Ingest p95 latency in seconds | `histogram_quantile(0.95, sum by (le) (rate(robot_black_box_http_request_duration_seconds_bucket{method="POST",route="/api/runs"}[5m])))` |
| Summary model p95 latency in seconds | `histogram_quantile(0.95, sum by (le) (rate(robot_black_box_summary_model_duration_seconds_bucket[5m])))` |
| Rejected summary responses | `rate(robot_black_box_summary_validation_failures_total[5m])` |
| Scrape health for the API and queue | `up{job=~"robot-black-box-.*"}` |

The demo stack uses a single PostgreSQL instance as the source of truth and a single API process per container. Workers can connect from separate hosts over a private network. PostgreSQL backups and failover are separate operational decisions. The dashboard reports database-backed queue counts and API latencies by route template, with no per-recording labels.
