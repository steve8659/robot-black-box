# Telemetry Fault Benchmark

The field replay checks telemetry freshness against original timestamps from five physical iRobot Create platforms in the first two UTIAS MR.CLAM recordings. Across 10 logs and **1,088,569 observations**, a 65 ms staleness deadline fired **2,772** times and a 215 ms deadline fired **995** times. The longest observed gap was **1.326 s**. [Full results with file fingerprints](mrclam-cadence-results.json)

## Replay the recorded timestamps

From the repository root with Python 3.12 or later, pass the original `RobotN_Odometry.dat` files to the analyzer.

```sh
python -m projects.telemetry_validation.field_replay \
  /path/to/MRCLAM_Dataset{1,2}/Robot*_Odometry.dat \
  --output /tmp/mrclam-cadence-results.json
```

The study used the odometry files in [this pinned mirror](https://github.com/doclorenzo/SLAM-Project/tree/729e8e35c27e9cfcd86ecefa294fca86aa59e576/data/raw). The report records a SHA-256 fingerprint for every analyzed file. The clocks and intervals come from the original robot logs. The study does not inject delays, reorder observations, or regularize their timestamps.

| Deadline since last logged observation | Intervals that crossed the deadline | Combined time stale before next observation |
| ---: | ---: | ---: |
| 15 ms | 344,165 | 4,112.174 s |
| 65 ms | 2,772 | 414.110 s |
| 215 ms | 995 | 209.903 s |
| 1,015 ms | 4 | 0.317 s |
| 5,015 ms | 0 | 0 s |

The five deadlines start with 15 ms, which comes from the data publisher's documented average logging rate of about 67 Hz. Every consecutive pair is replayed in file order. A record arriving at the deadline clears the watchdog before an alert. The report counts observed time over the deadline until the next recorded observation. It covers 4.70 combined robot-hours and leaves the unobserved interval after each log ends outside the measurement.

The odometry files contain timestamped forward and angular velocity commands. A long interval establishes that the log stayed silent for that duration. Identifying packets lost in transport, one-way network delay, or a robot fault would require independent sequence numbers and receiver timestamps.

Data credit goes to Keith Y. K. Leung, Yoni Halpern, Timothy D. Barfoot, and Hugh H. T. Liu, “The UTIAS Multi-Robot Cooperative Localization and Mapping Dataset,” IJRR 30(8), 2011. [Dataset and format](https://asrl.utias.utoronto.ca/datasets/mrclam/)

## Synthetic regression cases

The seeded MuJoCo run remains a reproducible transport-policy regression. It assigns sequence IDs and injects reordering, drops, clock skew, delayed packets, and repeated packets. In those controlled cases, 1 s of grace reduced premature loss alerts from 212 to 72, with simulated p95 alert delay increasing from 0.732 s to 1.732 s. Unresolved internal gaps can be declared at stream close by construction. Use the fixture for order, alert latency and boundary behavior. [Archived synthetic results](grace-window-results.json) · [Original regression demo](../../docs/demos/03_Telemetry_Fault_Benchmark_Demo.mp4)

```sh
python -m pip install '.[simulation,test]'
python -m projects.telemetry_validation.grace_window --seed 54 --seeds 12
python -m pytest projects/telemetry_validation
```

To re-render the archived synthetic regression as a PNG, install the charting dependencies and pass the benchmark JSON to the plot command.

```sh
python -m pip install -r projects/localization_lab/requirements.txt
python -m projects.telemetry_validation.plot_grace_window \
  projects/telemetry_validation/grace-window-results.json /tmp/grace-window.png
```
