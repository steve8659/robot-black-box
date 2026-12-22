# Grounded Incident Summaries

A telemetry assistant answers questions about simulated rover recordings with measurements tied to source reading IDs.

The archived operator Q&A holdout scored **25/30** with model assistance and **12/30** with rules. Median client latency was **63.9 seconds** over 25 attempted model requests. The separate 40-case root-cause diagnosis trial scored **3/40** with Qwen and **26/40** with rules for exact diagnoses with citations. The figures describe two different tasks and predate the current abstention checks. [Operator holdout and traces](qa_fresh/README.md) · [Diagnosis trial and traces](fresh_trial/README.md)

The current operator router honors an explicit model abstention. The scope check declines questions about chassis geometry, path length, and physical collisions because the recordings lack those measurements. Rules-only coverage counts require a request for telemetry. Regression tests cover unsupported collision counts alongside valid IMU and motor-command counts.

![An operator asks whether the rover moved during an IMU gap. The verified answer cites two IMU readings and two pose readings.](../../docs/demos/05_Cited_Operator_QA.gif)

[Watch the full cited answer demo](../../docs/demos/05_Cited_Operator_QA_Demo.mp4) · [System card](SYSTEM_CARD.md)

## Quickstart

Generate the sample recordings and run this question from the repository root. The optional local model interprets questions, and code calculates and validates answers against the recording. [Setup and operator walkthrough](OPERATOR_QA.md)

```sh
python -m projects.incident_summaries.operator_qa recordings/run-002.json 'Did the rover move during the IMU dropout?'
```

## See it in the replay

On the [standalone HTML demo file](../../Robot_Black_Box_Demo.html), choose **Download raw file**, open the downloaded page in a browser, and select `run-002`. The incident panel shows the 15-reading IMU gap. Expand **Cited readings** and select either bounding observation to inspect it in the timeline. `run-001` shows that the healthy capture had no supported transport faults. The standalone demo uses the rule template and runs offline.

For a live stack, start the telemetry API, simulation workers, summary worker, and Prometheus.

```sh
docker compose -f compose.yml -f compose.platform.yml up --build --wait --scale worker=2
```

Open the [local replay](http://127.0.0.1:8000/) and select `run-002`. The summary worker also processes new runs after the simulation outbox acknowledges telemetry delivery. The validated result is available from [the demo summary endpoint](http://127.0.0.1:8000/api/runs/run-002/summary).

## Skills demonstrated

| Skill | What to inspect |
| --- | --- |
| Grounding and data preparation | `evidence.py` derives sequence gaps, late first arrivals, and repeat deliveries from canonical channel IDs and integer timestamps. |
| Schema validation and citation checks | Each claim must match a derived finding and its source reading IDs exactly. Missing, altered, or repeated claims fail validation. |
| Evaluation and observability | `evaluate.py` compares raw model outputs with a rule baseline. The worker exposes model latency, token totals, priced-request coverage, and validation failures. |
| Durable AI workflows | `summary_queue.py` uses PostgreSQL leases, retry backoff, idempotent submission, and stale-worker fencing. |

## Architecture

```mermaid
flowchart TB
    A[Question and saved recording] --> B[Check question scope]
    B -->|Supported| C[Route to a telemetry operation]
    B -->|Unsupported| D[Abstain]
    C --> E[Compute facts and verify reading IDs]
    E -->|Verified| F[Cited answer]
    E -->|Insufficient evidence| D
```

The incident summary worker runs separately from operator Q&A.

```mermaid
flowchart TB
    A[Telemetry delivery acknowledged] --> B[PostgreSQL summary job]
    B --> C[Extract numeric evidence]
    C --> D{Configured model and sufficient evidence}
    D -->|Yes| E[Structured model response]
    E --> F{Matches every finding and citation}
    F -->|Yes| H[Render and persist summary]
    F -->|No| G[Rule template]
    D -->|No| G
    G --> H
    H --> I[Replay and cited readings]
```

## Run the evaluation

The [original cross-signal benchmark](DIAGNOSTIC_BENCHMARK.md) adds evidence from commands, wheel encoders, pose, and packet delivery. It now serves as a regression suite. The [fresh frozen-rule trial](fresh_trial/README.md) uses a separate randomized corpus. The [original-corpus rerun](LEGACY_REPLAY.md) preserves the model responses and compares which cases each method classified correctly.

```sh
python -m pip install '.[simulation,test]'
python -m projects.incident_summaries.evaluate --mode fixture --seeds 8 --gate
python -m pytest projects/incident_summaries tests/test_incident_summary_queue.py
```

The evaluation derives packets from MuJoCo and injects labeled transport faults using the existing benchmark. It includes clean and intentionally sparse cases. Ground-truth labels are kept out of the rules and model prompts. All three methods use the same cases. The plain model gets numeric packets, the grounded model gets the derived evidence, and the rule baseline directly renders the evidence.

The report measures exact fault-type and status accuracy, citation precision, unsupported claims, abstention decisions, p95 candidate latency, and reported tokens. Estimated cost per labeled incident appears when both token rates are configured and usage is available for every labeled incident. An unreported price stays `null`. Raw scores are computed before fallback. Missing or malformed completions are counted separately and cannot pass the gate by making zero claims.

GitHub Actions gates the deterministic fixture on exact fault types and abstention decisions, verified citations, and zero unsupported claims. A negative-control test deliberately substitutes an unknown citation and requires the gate to reject it. The fixture checks the system contract. Real-model scores are measured in a separate run against a local model endpoint.

### Run against a local model

The measured comparison used one Qwen2.5-1.5B-Instruct Q4_K_M model for both strategies. The CPU runtime was [llama.cpp build b13562](https://github.com/ggml-org/llama.cpp/releases/tag/b13562) with six threads and one slot. The [pinned GGUF](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/blob/dd26da440ef0330c47919d1ecae0966d24022222/qwen2.5-1.5b-instruct-q4_k_m.gguf) has SHA-256 `6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e`.

```sh
llama-server -m qwen2.5-1.5b-instruct-q4_k_m.gguf \
  --alias qwen2.5-1.5b-instruct-q4-k-m --host 127.0.0.1 --port 18765 \
  -c 8192 -t 6 -tb 6 -ngl 0 -np 1 --no-context-shift --reasoning off --no-webui
```

```sh
python -m projects.incident_summaries.evaluate --mode local \
  --endpoint http://127.0.0.1:18765/v1 --model qwen2.5-1.5b-instruct-q4-k-m \
  --seeds 1 --max-sequences 12 --timeout 90 --max-tokens 1200 \
  --output results-local-qwen.json
```

For a running worker, set `RBB_MODEL_ENDPOINT` and `RBB_MODEL_NAME` to the private service the worker can reach. Set `RBB_MODEL_TIMEOUT` for its response budget. Set `RBB_MODEL_INPUT_USD_PER_MILLION` and `RBB_MODEL_OUTPUT_USD_PER_MILLION` when you have the pricing for that service.

## Results

| Operator Q&A evaluation | Rules only | Model-assisted |
| --- | ---: | ---: |
| [Fresh holdout](qa_fresh/README.md) | 12/30 | 25/30 |
| [Original holdout](qa_expanded/README.md) | 19/30 | 28/30 |
| [Forecast regression on the original questions](qa_expanded/README.md#evaluation-history-and-forecast-regression) | 20/30 | 29/30 |

Each score counts exact cited answers and correct abstentions. The two holdouts use different recordings and questions.

### Incident summary evaluation

The separate incident summary experiment used six cases from seed 42, covering a healthy capture, four labeled incidents, and one sparse capture. The table records each candidate before fallback. The [raw evaluation JSON](results-local-qwen.json) contains per-case acceptance and method totals.

| Method | Exact fault types and status | Citation precision | Unsupported claims | Correct abstention decisions | Accepted | p95 | Estimated token cost per incident |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Rule template | 6/6 | 24/24 | 0/16 | 6/6 | 6/6 | 16 ms | $0 |
| Plain model | 0/6 | 0/1 | 1/1 | 0/6 | 0/6 | 90.14 s | Unpriced |
| Grounded model | 3/6 | 2/2 | 0/1 | 3/6 | 3/6 | 90.19 s | Unpriced |

Five plain requests and three grounded requests reached the 90-second timeout. The grounded model correctly handled the healthy, dropout, and sparse cases. Its citation and unsupported-claim rates come from one emitted claim with two citations. The grounded candidate correctly abstained on the sole sparse case, while the plain candidate invented a claim. Hosted inference fees were zero. CPU hardware and electricity were outside the experiment's cost scope.

In a separate production-path smoke test, the validator accepted Qwen's 15-reading IMU gap from a full 585-packet run. Reading IDs `R40` and `R41` bracketed it at 3.900 and 5.500 seconds. The call used 302 input and 122 output tokens and took 49.41 seconds. The benchmark table excludes this run.

The rules are the default. The tested model increased latency and accepted fewer cases than the rules. A next measurement could have the model return ordered finding IDs, then let code attach the already-verified values and citations. That would test whether smaller responses avoid decode timeouts without changing the evidence contract.

## Design decisions

- Operator Q&A routes to a bounded telemetry operation. Code computes the values and validates the requested scope and reading IDs before presenting an answer.
- The prompt contains recognized channel names, reading IDs, integer sequences and timestamps. User-supplied scenario names, metric names, and arbitrary text are excluded. The model receives no tools or permissions.
- An IMU gap is supported by actual readings on both sides. The summary does not infer capture timestamps for readings that never arrived or diagnose a physical root cause.
- The model can select ordering and emphasis. Numeric claims must match a deterministic finding, and the prose renderer expresses only those validated facts. When coverage is too sparse for a conclusion, the production worker abstains without a model call.
- The ingestion API stores a canonical recording with unique channel and sequence pairs. Duplicate-arrival evaluation uses the raw replay stream before ingestion deduplicates it. An API-backed summary can assess evidence retained in the stored recording.
- For local monitoring, `robot_black_box_summary_model_duration_seconds` exposes latency buckets. The validation-failure rate is the rate of `robot_black_box_summary_validation_failures_total` divided by the rate of `robot_black_box_summary_model_requests_total`. Estimated cost is paired with `robot_black_box_summary_priced_requests_total` so an unpriced run is visible. The Compose configuration scrapes one summary-worker target.

## Limitations

The original Qwen2.5-7B-Instruct Q4_K_M Q&A benchmark measured **76.0 seconds p95** for model requests on the CPU host. A cited historical measurement can still answer the wrong question. The benchmark covers simulated recordings and a limited set of telemetry operations.

## What I'd do next

Benchmark a smaller local model, the same checkpoint on a GPU, and a hosted model on a fresh held-out question set. Keep the routing schema and citation checks fixed, and report answer accuracy, abstention, p95, and measured cost per question.
