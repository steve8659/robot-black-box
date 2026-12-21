# Robot Black Box

Replay a robot simulation incident and compare missing sensor readings with an overhead view of the rover at the same instant.

Robot Black Box brings the incident-recording idea from commercial trucking to robot simulation. It captures two matched MuJoCo runs, stores them in PostgreSQL, and replays them in a browser. The explorer works on desktop and phone.

## Computer science and robotics projects

| Track | Project | Skills demonstrated | Verified demo result |
| --- | --- | --- | --- |
| Computer science · Platform engineering | [Simulation Job Queue](projects/simulation_queue/) | SQLite transactions, concurrent workers, idempotent requests, recovery | A replacement worker recovered an expired lease and saved 585 readings. The stale worker’s write was rejected. |
| Computer science · Backend performance | [Telemetry Ingestion Load Lab](projects/ingestion_load_lab/) | FastAPI, PostgreSQL, concurrency, data consistency, p50/p95 latency | Verified all 2,400 stored samples after 16 deliveries across 4 workers, plus 4 conflicting writes. |
| Robotics · Simulation validation | [Telemetry Fault Benchmark](projects/telemetry_validation/) | MuJoCo fault injection, telemetry analysis, precision and recall | Across 60 controlled replays, end-of-run reconciliation reduced false loss alerts from 96 to 0. |
| Robotics · State estimation | [Rover Localization Under Sensor Loss](projects/localization_lab/) | Kalman filtering, sensor fusion, uncertainty, position error analysis | After simulated position fixes resumed, position RMSE fell from 0.377 m with odometry alone to 0.045 m with fusion across 8 runs. |

## See the incident in 30 seconds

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

```sh
python -m pytest tests projects
node --test tests/vision.test.mjs
```

Set `TEST_DATABASE_URL` to a PostgreSQL test database to include the API integration tests. They use a temporary schema and cover duplicate ingestion, time-window boundaries, and invalid inputs. The Python tests also verify the matched simulator runs and decode the MCAP messages. The Node tests verify that the detector reads its location from frame pixels.

The roadmap includes physical sensor simulation, a C++ analyzer, and comparison against recordings from a real robot.

The vision replay was inspired by the computer-vision segment in [Jackk.flick’s reel](https://www.facebook.com/reel/1481121640188785/).
