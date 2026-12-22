# Telemetry Fault Benchmark

The fault detector processed **166,758 unmodified IMU and odometry messages** across two recorded ROS1 bags. Using the original sequence numbers, source stamps, and recorder times, it flagged **75 unresolved sequence entries** and **41,656 messages** older than 50 ms at the recorder. All age alerts came from one derived odometry topic. [Per-bag, per-topic report](rosbag-detector-results.json)

## Replay real ROS messages through the detector

The replay feeds the existing grace-window detector the sequence and timestamp in each ROS1 `Header`, the rosbag record time, and a digest of each serialized message for duplicate comparison. It keeps separate publisher connections in separate sequence spaces. The input is the original recording with its observed timing.

| ROS topic | Received | Unresolved sequence entries, 200 ms grace | Age above 50 ms |
| --- | ---: | ---: | ---: |
| `/mavros/imu/data_raw` | 41,750 | 0 | 0 |
| `/mavros/imu/data` | 41,695 | 0 | 0 |
| `/ekf_quat/ekf_odom` | 41,657 | 37 | 0 |
| `/fusion_odometry/lazy_point_odom` | 41,656 | 38 | 41,656 |

Both bags produced the same unresolved counts under every grace policy, and no sequence alert was followed by a later receipt. The two odometry topics can share upstream messages. Their alerts count topic-sequence pairs. The recorder age can include processing, buffering, and clock effects. A producer-side reference would be needed to attribute a missing sequence to transport or score detector accuracy.

Install the optional ROS dependency and download the two source bags. Use `--topic` to select a specific sequenced IMU or odometry topic. The replay expects each selected ROS publisher to keep a continuous sequence space during recording.

```sh
python -m pip install '.[ros]'
python -m projects.telemetry_validation.rosbag_replay odom-run047.bag odom-run051.bag \
  --output /tmp/rosbag-detector-results.json
```

Data credit goes to Yang Liu's odometry dataset, released under CC BY-NC 4.0. Save the source bags as the filenames shown above. The report preserves both source fingerprints. [Dataset](https://huggingface.co/datasets/YangLiu1021/odom_dataset) · [Run 047](https://huggingface.co/datasets/YangLiu1021/odom_dataset/resolve/6ac394eef603e8efbfdc9d15f718e85835eee6bb/raw/sessions/2026-05-09_164723_autocircle_xyz_pro_run047/bag.bag) · [Run 051](https://huggingface.co/datasets/YangLiu1021/odom_dataset/resolve/6ac394eef603e8efbfdc9d15f718e85835eee6bb/raw/sessions/2026-05-09_175702_autocircle_drop_pro_run051/bag.bag)

## Replay the recorded timestamps

The companion freshness study covers 10 logs from five physical iRobot Create robots in the first two UTIAS MR.CLAM sessions. Across 1,088,569 readings, the 65 ms deadline fired 2,772 times. [MR.CLAM cadence results](mrclam-cadence-results.json)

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
