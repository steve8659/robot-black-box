# Telemetry Fault Benchmark

A seeded MuJoCo benchmark compares when telemetry detectors declare missing rover readings and how often those alerts are wrong.

Across **84 matched replays**, a **1-second grace window** cut false loss alerts from **212 to 72** and still found all **302** injected missing readings. The p95 alert delay increased from **0.732 s to 1.732 s**. With a stream-close flush, the 5-second window also found all 302 losses and raised 48 false alerts.

![Tradeoff between false loss alerts and p95 alert delay. All six policies found 302 losses. The 5-second grace window declared 162 of those at stream close.](grace-window-tradeoff.png)

[Full measured report](grace-window-results.json) · [Original benchmark demo](../../docs/demos/03_Telemetry_Fault_Benchmark_Demo.mp4)

<details>
<summary>10-second clip of the original benchmark</summary>

![The original benchmark compares streaming gap alerts with reconciliation at replay close.](../../docs/demos/03_Telemetry_Fault_Benchmark.gif)

</details>

**Portfolio topic** Robotics simulation validation and observability

## Quickstart

Use Python 3.12 or later and run the benchmark headlessly on CPU from the repository root.

```sh
python -m pip install '.[simulation,test]'
python -m projects.telemetry_validation.grace_window --seed 54 --seeds 12 > /tmp/grace-window-results.json
python -m pytest projects/telemetry_validation
```

The original 60-replay experiment is still available through `python -m projects.telemetry_validation.benchmark --seed 42 --seeds 12`. To redraw the new chart, install Matplotlib and pass the sweep JSON to the plot command.

```sh
python -m pip install matplotlib
python -m projects.telemetry_validation.plot_grace_window /tmp/grace-window-results.json /tmp/grace-window-tradeoff.png
```

## Architecture

```mermaid
flowchart TB
    A[Seeded MuJoCo recording] --> B[Schedule losses and arrivals]
    B --> C[Observed receiver stream]
    C --> D[Immediate, grace, or closure policy]
    B --> E[Evaluator-only labels and capture times]
    D --> F[Score alerts and delay]
    E --> F
```

## Results

| Loss alert policy | Detected losses | True losses flushed at close | False loss alerts | p95 capture-to-alert delay |
| --- | ---: | ---: | ---: | ---: |
| Immediate sequence gap | 302/302 | 0 | 212 | 0.732 s |
| 50 ms grace | 302/302 | 0 | 191 | 0.782 s |
| 200 ms grace | 302/302 | 0 | 121 | 0.932 s |
| 1 s grace | 302/302 | 0 | 72 | 1.732 s |
| 5 s grace | 302/302 | 162 | 48 | 5.624 s |
| Reconcile at receiver close | 302/302 | 0 | 24 | 13.000 s |

The p95 is a nearest-rank percentile over detected true losses. It runs from each missing reading's simulator capture time to the alert on the receiver clock. Even the immediate policy waits for a later sequence to expose the gap.

### What changed at close

The first scoring pass ended the replay with 162 true losses still waiting for their 5-second timers. It reported 140/302 detections, 24 false alerts, and 5.717 s p95 over its 140 detections. On the same inputs, flushing known unresolved gaps at close declares all 162 pending losses. The flush also declares 24 gaps whose packets are scheduled beyond the receiver cutoff. The new p95 covers all 302 detections, so the change in p95 includes a change in which alerts the percentile counts. [Prior measured report](https://github.com/steve8659/robot-black-box/blob/e9cca25ae9cd24226402ec1dff025c34ec72d9a5/projects/telemetry_validation/grace-window-results.json)

| 5-second policy true losses | Count | Minimum delay | p50 delay | p95 delay | Maximum delay |
| --- | ---: | ---: | ---: | ---: | ---: |
| Five-second timer expired | 140 | 5.109 s | 5.332 s | 5.717 s | 5.817 s |
| Pending timer flushed at stream close | 162 | 2.200 s | 2.500 s | 2.900 s | 3.000 s |

Each delay is the alert timestamp minus the simulator capture timestamp. On the same 84 replays, group detected losses using `Detection.flushed_at_close` and take nearest-rank percentiles within each group. The stream-close group was captured late in the replay. Its timers were still open when the common 14-second receiver cutoff forced a decision. [Detector and replay code](grace_window.py)

### Where the 5-second false alerts came from

| Scenario | Timer expired, packet arrived by close | Gap flushed, packet scheduled beyond close | Total |
| --- | ---: | ---: | ---: |
| Very late | 12 | 12 | 24 |
| Mixed | 12 | 12 | 24 |
| Other five scenarios | 0 | 0 | 0 |
| Total | 24 | 24 | 48 |

The timer group arrived 0.156–0.999 s after its loss alerts, within observation. The flush group was scheduled 0.260–0.283 s beyond the cutoff. Both groups were injected delays, which makes their loss declarations false alerts under simulator ground truth. [Per-scenario counts](grace-window-results.json)

### Where the 1-second false alerts came from

| Scenario | Received after the alert and by close | Scheduled to arrive after close | Total |
| --- | ---: | ---: | ---: |
| Very late | 24 | 12 | 36 |
| Mixed | 24 | 12 | 36 |
| Other five scenarios | 0 | 0 | 0 |
| Total | 48 | 24 | 72 |

The timer starts when a higher sequence exposes a gap on the receiver. The 48 readings that arrived by close came more than one second after the receiver first saw their gap. The 24 beyond the cutoff were unavailable to the receiver, and the simulator still scores them as false loss alerts because it knows they eventually arrive.

In the isolated reordering scenario, 96 physically late arrivals generated 59 immediate false loss alerts. All six policies identified 72 identical duplicates and 48 conflicting duplicates. Across the full sweep, raw sender-versus-receiver timestamp subtraction found 232 of 288 physically late deliveries and produced 5,654 false late alerts. The clock-skew control alone produced 2,880 of those false late alerts with zero physically late packets. [Per-scenario tables](grace-window-results.json)

The original 60-replay benchmark measured simpler faults and used a synchronized clock. Immediate alerts had 96 false losses and found 143 actual dropouts. End-of-run reconciliation also found all 143 and reduced false loss alerts to zero. [Original implementation](benchmark.py)

## Design decisions

- The 12 MuJoCo seeds, 54–65, each run through seven scenarios: healthy, out-of-order, skewed clock, burst loss, very late, changed duplicates, and a mixed case. Ordinary jitter remains in every scenario. The evaluator labels physically lost packets and computes physical lateness from the original simulator clock, including arrivals scheduled beyond observation. The detectors receive only the observed stream and the receiver cutoff.
- All policies see the same receiver-ordered packets through **two seconds after the 12-second capture**. Each newly visible gap starts an independent receipt-time timer. A packet arriving at its exact deadline cancels the alert. At the cutoff the receiver first processes any boundary receipts, then declares unresolved internal gaps with pending timers. A packet arriving after an alert leaves that alert in the score.
- Source clock offset and drift alter advertised capture timestamps while leaving physical arrival times unchanged. The 50 ms late-delivery check uses those advertised timestamps, so the experiment shows why synchronized time matters. Payload comparison flags a conflicting repeated sequence and preserves the first observed values for comparison.

## Limitations

These are synthetic runs, with no measured prevalence claims about field faults. The missing-packet scorer covers internal, observable gaps and uses a finite receiver cutoff. The duplicate check compares exact values and cannot decide which payload is correct. Sender clock correction, alert retractions, sequence resets, and bounded retention for a continuous service need separate experiments.

## What I'd do next

Choose a grace period against a stated alert-delay and recall target. For an adaptive policy, measure the receiver-clock time from observing a gap to receiving its late packet. Estimate a high percentile using only durations observed before each new gap. Evaluate it on separate recordings with production jitter and calibrated clocks.
