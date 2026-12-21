# Telemetry Fault Benchmark

**Portfolio topic** Robotics simulation validation and observability

A brief break in a sensor's sequence can mean packet loss or an unusually late reading. This benchmark uses Robot Black Box's MuJoCo rover to measure how often those two explanations get confused. It also checks whether duplicate deliveries show up as a separate fault.

## Skills demonstrated

- **Robotics simulation and fault injection** — Run a headless MuJoCo rover across 12 seeds, then inject loss, delays, and duplicates across 60 controlled replays.
- **Telemetry and reliability engineering** — Correlate per-channel sequence numbers with capture and arrival timestamps. End-of-run reconciliation removed 96 false loss alerts on these simulated recordings.
- **Test design and measurement** — Keep evaluator labels out of detector inputs, use healthy controls, and report precision and recall for each fault class. The automated tests exercise late-arrival handling, duplicate packets, deterministic injection, and the real simulator.

## Run the benchmark

Use Python 3.12 or later and run these commands from the repository root.

```sh
python -m pip install '.[simulation]'
python -m projects.telemetry_validation.benchmark --seed 42 --seeds 12
```

The simulator runs headless on CPU. The benchmark also supports `--json` for automated comparisons. Install `.[simulation,test]` to run the project's checks.

```sh
python -m pytest projects/telemetry_validation/test_benchmark.py
```

## Results from 60 replays

| Detection strategy | Missing readings | False loss alerts | Late readings detected | Duplicates detected |
| --- | ---: | ---: | ---: | ---: |
| Immediate sequence-gap alerts | 143 of 143 | 96 | 0 of 96 | 0 of 72 |
| End-of-run reconciliation | 143 of 143 | 0 | 96 of 96 | 72 of 72 |

The default run uses seeds 42–53. Each seed produces five replay cases with benign arrival jitter, including a healthy control and a compound fault case. Neither detector raised a false alert on the healthy controls in this run. The command reports true positives, false positives, false negatives, precision, and recall per class. Precision is undefined when a detector makes zero predictions for a class.

## How the benchmark works

1. Generate one 12-second MuJoCo recording per seed and replay its timestamped packets with seeded transport jitter.
2. Inject known missing readings, delayed deliveries, and extra copies. Keep evaluator labels as separate packet-level facts keyed by fault, channel, and sequence.
3. Give each detector only the observed arrival stream. The immediate baseline reports a gap as soon as it sees a forward jump. The reconciler waits for replay closure, compares the first arrival to a 50 ms delivery budget, and separates duplicates from missing sequence numbers.
4. Compare the returned alerts with evaluator labels. A false dropout on a delayed packet counts against dropout precision, and missing its delay counts against late-delivery recall.

The reconciler trades immediate alerts for a more accurate retrospective diagnosis. The experiment assumes synchronized capture and arrival clocks, stable sequence numbers, and access to the complete arrival stream at replay closure. It scores only internal gaps between observed sequences. Delays and jitter are deliberately distinct in these controlled cases. The reported results characterize this simulated benchmark under those assumptions.
