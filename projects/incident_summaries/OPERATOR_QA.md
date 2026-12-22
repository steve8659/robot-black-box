# Ask a rover recording

Ask what happened in a captured rover run using ordinary language. The tool answers with measurements and references to the readings that support them.

## Try the dropout recording

Run these commands from the repository root with Python 3.12 or later.

```sh
python -m pip install '.[simulation,test]'
python -m robot_black_box.simulator --output-dir recordings
python -m projects.incident_summaries.operator_qa recordings/run-002.json \
  'Did the rover move during the IMU dropout?'
```

A straightforward question works without a model. The example uses the timings that bound the missing IMU readings, then computes net displacement from pose readings strictly inside that interval. The JSON includes the original IMU and pose observations indexed by reading ID. This establishes observed position change between the cited poses. Continuous motion and the cause of the dropout require other evidence.

For flexible phrasing, start an OpenAI-compatible local inference service, then add its loopback address and served model name.

```sh
python -m projects.incident_summaries.operator_qa recordings/run-002.json \
  'Could I still see the rover changing where it was while the inertial sensor went quiet?' \
  --model-endpoint http://127.0.0.1:18767/v1 --model qwen25-7b-q4km \
  --trace-file operator-qa-trace.json
```

The trace is optional and writes to a new local file. It contains the question, structured request, raw response envelope, validation result, latency, and cited answer. Review traces before sharing them if questions contain private information.

## What can it answer?

| Question | How the answer is checked |
| --- | --- |
| Which IMU readings went missing? | A verified sequence gap with an observed reading on each side. |
| Did the rover move during the missing-IMU window? | The gap boundaries set the window. Two cited poses strictly inside support the reported net displacement. |
| Did the wheels spin at about the same rate from 5 to 7 seconds? | Absolute speeds averaged over shared timestamps, with both encoder observations cited for every pair. |
| How far did it move from 5 to 7 seconds? | Net displacement between the first and last usable pose readings in the interval. |
| Were there any late readings? | Sample and arrival times checked against the 50 ms delivery threshold. |
| Why did the IMU stop reporting? | The request needs evidence of cause, so the tool abstains. |
| How far will the rover move after the recording stops? | The forecast falls outside the recorded window, so the tool abstains before routing. |

## Evidence contract

1. The local model receives the question and the allowed operation schema. It proposes one operation and one known channel. The program keeps the recording, timestamps, values, and citations local.
2. The program extracts the time window from the question, validates the requested channel, and checks a recognized explicit request against the proposed operation. Unsupported measurements and insufficient evidence produce an abstention. An explicit model `unsupported` decision takes precedence over a keyword match. Explicit requests can still use the rule fallback when the model is unavailable or returns an invalid route.
3. Existing transport evidence checks validate gaps and late deliveries. The answer verifier independently recomputes every numeric fact and required citation from the recording, and verifies the complete displayed text against those facts.

The explorer and summary worker are unaffected. This tool runs on an explicitly selected recording file and opens no public endpoint. Its vocabulary is limited to the operations above. Results about missing or late data describe the observed window, and absence of leading or trailing packets cannot be inferred without outside timing information.

## Compare with the fallback

The [expanded evaluation](qa_expanded/README.md) covers 36 questions across six simulated recordings, with a separate 30-question holdout. The six-question demo below provides a small, reproducible example.

The six-question evaluation runs both paths on a seed-42 MuJoCo capture with the same IMU dropout. It checks the chosen operation, evidence-bearing facts, exact time scope where requested, and one causal abstention. Counts and displacement are checked independently of the model response.

```sh
python -m projects.incident_summaries.evaluate_operator_qa \
  --model-endpoint http://127.0.0.1:18767/v1 --model qwen25-7b-q4km \
  --output operator-qa-results.json --progress operator-qa-progress.jsonl
python -m pytest -q projects/incident_summaries/test_operator_qa.py
```

The optional progress file records the manifest and each completed case immediately. This run provides a checkable demo and a comparison with the implemented fallback.

## Measured result

Qwen2.5-7B-Instruct Q4_K_M passed five of six questions on the same seed-42 MuJoCo recording. The fallback alone passed two. The model interpreted three paraphrases the fallback could not parse. Four correct answers used the model, and the causal question was correctly declined before inference. The five serial model calls returned in 34.0–65.2 seconds on the replacement CPU host using llama.cpp build b13562. [Raw requests, responses, and cited answers](results-operator-qa-7b.json)

| Operator request | Checked outcome |
| --- | --- |
| Whether the rover changed position while the inertial sensor went quiet | 15 missing readings bracketed at 3.9–5.5 s. The pose changed by 0.674308 m between two observations strictly inside the gap. |
| Which stretches of inertial telemetry were absent | IMU sequences 40 through 54, with R40 and R41 as boundary readings. |
| Whether the wheels turned at similar rates from 5 to 7 seconds | Mean absolute rates of 4.789286 rad/s on the left and 6.054585 rad/s on the right, from 21 paired timestamps. |
| The later time bracketing the inertial silence | The model again selected late deliveries. The boundary intent check caused an abstention, which counted as a miss. |

The original run produced the same totals and answered that last question with unrelated but cited delivery evidence. The workspace reset removed its raw archive. The linked report is the rerun with the boundary intent check enabled. It preserves all five raw HTTP responses and the policy abstention. The questions and model prompt stayed fixed.
