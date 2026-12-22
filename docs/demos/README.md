# Robot Black Box video demos

[Watch the 30-second Robot Black Box demo](Robot_Black_Box_30_Second_Demo.mp4) to follow an IMU dropout from the rover replay to the cited readings. [Editable Remotion source](../../projects/portfolio_demo/)

Each project walkthrough below takes about two minutes.

| Project | What you can see | Video |
| --- | --- | --- |
| **1. Simulation Job Queue** | A local worker loses its claim. Another worker takes over and sends the recording, while the queue rejects a late write. The demo labels the local recovery run and the archived PostgreSQL delivery evidence. | [Watch the queue recover](01_Simulation_Queue_Demo.mp4) |
| **2. Telemetry Ingestion Load Lab** | The matched 200-client benchmark compares latency, throughput, and read-back checks before and after tuning. | [See the benchmark](02_Telemetry_Ingestion_Load_Demo.mp4) |
| **3. Telemetry Fault Benchmark** | A detector distinguishes a late arrival from a lost reading. The replay totals show what changed when the detector reconciled its alerts. | [See the fault replay](03_Telemetry_Fault_Benchmark_Demo.mp4) |
| **4. Rover Localization Under Sensor Loss** | Historical experiment with truth-derived noisy displacement and position fixes. The current study uses simulated encoder and gyro readings. | [Watch the original recovery demo](04_Rover_Localization_Demo.mp4) |
| **5. Grounded Incident Summaries** | An archived model-assisted answer cites the readings that bound an IMU gap and the poses that establish movement. A local check reproduces the values and shows when the tool declines to answer. | [Check the cited answer](05_Cited_Operator_QA_Demo.mp4) |

The recordings use simulated telemetry. The queue demo uses local test evidence. The [deployment guide](../../infra/README.md) includes a separate acceptance test for a live host.
