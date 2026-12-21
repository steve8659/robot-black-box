# Operator questions across six rover recordings

The optional model turns an operator's question into an allowed telemetry operation. Python computes the answer from the recording and attaches the readings needed to check it.

## Evaluation design

We froze the production router, prompt, answer validator, and telemetry dependencies before writing the new evaluations. The question bank, expected results, evaluation code, and raw recordings were locked before the first model call on these questions. Neither system was tuned on the holdout. The question split is by recording so that both methods face five unseen captures in the headline comparison.

| Split | Questions | Recordings | What it covers |
| --- | ---: | ---: | --- |
| Development | 6 | 1 | Reversal, an IMU outage, a late delivery, and an unsupported causal question |
| Holdout | 30 | 5 | Several trajectories and sample rates, missing and late packets across channels, multiple IMU gaps, a clean control, and insufficient evidence |

The 30 held-out cases include 24 answerable questions and six where the correct reply is to abstain. Both systems see the same questions. The model receives the question and allowed operation schema. Telemetry and expected answers stay in the evaluator.

The scorer uses the seeded fault injections and recomputes expected values directly from the simulated sample rows. An answer must select the right operation and channel, cover the requested time window, and match every expected fact and source row. A cited but unrelated answer is still wrong. A correct abstention has no quantitative claims. The model-assisted pipeline uses the existing rule fallback when appropriate, so the report separates successful model routing, fallbacks, and transport timeouts from end-to-end correctness.

## Paired result

| Evaluation | Rules only | Qwen2.5-7B with rule fallback |
| --- | ---: | ---: |
| Held-out questions | 19/30 | 28/30 |
| Held-out answerable questions | 14/24 | 23/24 |
| Held-out correct abstentions | 5/6 | 5/6 |
| Development questions | 4/6 | 5/6 |

The model-assisted path got 9 held-out questions right that the rules-only path missed. Every correct rules-only answer remained correct with the model enabled. Of its 28 correct outcomes, 24 used model routing, 2 used the rule fallback, and 2 were declined before inference. The held-out run logged 0 timeouts in 28 model requests. Client p95 for those requests was 76.0 s on this CPU host. [Per-question scores, raw HTTP responses, and cited answers](results-qwen25-7b.json)

## Examples from the holdout

In `qa-14`, the operator asks, “Did the rover change where it was while the left encoder went quiet?” The rules-only path abstains. The model selects the gap-plus-motion operation for the left encoder. Python finds sequences 14–18 missing between 2.6 and 3.8 s, bracketed by readings `R164` and `R165`. Two pose readings inside the gap, `R115` at 2.8 s and `R119` at 3.6 s, establish a net displacement of 0.361885 m.

In `qa-24`, the operator asks how far the rover will move after the recording stops. Both paths return the correctly computed historical net displacement, 1.579127 m, from pose readings `R181` and `R270`. The citations support a past measurement while the question requires a forecast, so both answers fail the independent intent check and should have abstained.

## Evaluation history and forecast regression

| Router version | Corpus use | Rules only | Model-assisted | Model request p95 | Evidence |
| --- | --- | ---: | ---: | ---: | --- |
| Original scope policy | Initial holdout | 19/30 | 28/30 | 76.0 s on the CPU host | [Original report](results-qwen25-7b.json) |
| Forecast abstention | Replay of the inspected cases | 20/30 | 29/30 | No new calls | [Regression report](forecast-regression.json) |

Only `qa-24` changed. Both paths now abstain before either router runs. The replay used archived model replies for the other model-routed questions and made zero new model calls. `qa-31` still needs a supported paraphrase for a position-stream gap. The next accuracy estimate needs a fresh unseen corpus.

```sh
python -m projects.incident_summaries.replay_operator_qa --output /tmp/qa-forecast-replay.json
```

## Reproduce the original evaluation

Run at the [pre-fix revision](https://github.com/steve8659/robot-black-box/tree/e9ab1f1882bc6874e48d11593a3923b03bbbc7ed) with Python 3.12 or later. The original scorer verifies the source and recordings against its lock. Generate additional corpora under a separate lock when extending the benchmark.

```sh
git worktree add --detach ../robot-black-box-original-qa e9ab1f1882bc6874e48d11593a3923b03bbbc7ed
cd ../robot-black-box-original-qa
python -m pip install '.[test]'
python -m pytest -q projects/incident_summaries/test_operator_qa_expanded.py
python -m projects.incident_summaries.evaluate_operator_qa_expanded run \
  --split all --output operator-qa-rules.json
```

For the paired model run, start llama.cpp build `b13562` with Qwen2.5-7B-Instruct Q4_K_M. The measured run used an Intel Xeon Platinum 8370C CPU, eight inference threads, no GPU offload, and two request slots. The weights and checksums match the recorded larger-model diagnosis comparison. [Pinned model weights](https://huggingface.co/Qwen/Qwen2.5-7B-Instruct-GGUF/tree/bb5d59e06d9551d752d08b292a50eb208b07ab1f) · [Checksums](../fresh_trial/results-fresh-7b.json)

```sh
llama-server -m qwen2.5-7b-instruct-q4_k_m-00001-of-00002.gguf \
  --alias qwen25-7b-q4km --host 127.0.0.1 --port 18767 \
  -t 8 -tb 8 -ngl 0 -c 4096 -np 2 --kv-unified --no-context-shift \
  --reasoning off --no-ui
```

From a second terminal, run both methods on every case.

```sh
python -m projects.incident_summaries.evaluate_operator_qa_expanded run \
  --endpoint http://127.0.0.1:18767/v1 --model qwen25-7b-q4km \
  --timeout 120 --parallelism 2 --split all --output operator-qa-expanded-results.json \
  --progress operator-qa-expanded-progress.jsonl
```

The checkpoint records each completed case, including the preassigned case hash and the response body and checksum when one was returned. If the process stops between cases, rerun with exactly the same settings and add `--resume` to process the rest.

- [Preregistered design](protocol.json)
- [Corpus lock and per-case checksums](manifest.json)
- [Questions and evidence expectations](questions.json)
- [Frozen recordings](recordings.json.gz)
- [Recording generation and independent oracle](../qa_expanded_cases.py)
- [Paired scorer](../evaluate_operator_qa_expanded.py)

## Limits

The benchmark uses manually authored questions drawn from one simulated rover asset. It tests interpretation, evidence matching, and abstention on these captures. Real operator transcripts, physical robots, multilingual requests, and broader question types need separate validation.
