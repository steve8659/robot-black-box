# Frozen diagnostic rules on 40 fresh cases

We froze the existing diagnosis rules and ran them on 40 newly simulated recordings. The frozen cross-signal rules correctly diagnosed and cited 26 of 40 cases.

| Method | Correct assessment | Exact assessment and citations | Passed its evidence policy |
| --- | ---: | ---: | ---: |
| Original timing-only projection | 5/40 | 0/40 | 0/40 |
| Frozen cross-signal rules | 26/40 | 26/40 | 40/40 |
| Qwen2.5-7B-Instruct, archived replay | 9/40 | 3/40 | 4/40 |

The timing projection emits only a transport-gap label or no assessment. The cross-signal policy checks whether the cited evidence supports an assessment under its own rules. A policy pass can still disagree with the simulated intervention, as 14 cases demonstrate here.

| Injected assessment | Cross-signal exact matches |
| --- | ---: |
| Normal motion | 5/5 |
| Expected stop | 3/5 |
| Low drive response | 0/5 |
| Traction or pose disagreement | 0/5 |
| Asymmetric drive response | 4/5 |
| Transport gap | 4/5 |
| Insufficient evidence | 5/5 |
| Ambiguous response | 5/5 |

For example, `fresh-03` has comparable reverse commands and one side turning about half as fast as the other. Both wheels still cross the frozen moving threshold, so the rules call it normal. In `fresh-28`, an actual three-reading gap overlaps unequal drive commands. The rules return an ambiguous response because one command falls below their active band. The recorded per-case results preserve these misses. [Rule outputs](rule-results.json)

## Larger model on the same cases

Qwen2.5-7B-Instruct Q4_K_M produced a correct assessment with complete citations on **3/40 attempts (7.5%)** and **3/28 returned responses (10.7%)**. The first rate includes the request deadline. The second rate measures the returned answers.

| Request outcome | Count |
| --- | ---: |
| Returned a correct assessment with complete citations | 3 |
| Returned an answer that missed the exact assessment or citation requirement | 25 |
| Reached the 120-second deadline before a response was received | 12 |

Of the 28 returned answers, nine selected the right label and four passed the evidence policy. The policy checks whether the cited signals support a conclusion. Exact scoring also requires that conclusion to agree with the independent case label.

`fresh-28` was the only case where the model chose the correct label and the rules did not. It cited the transport gap and omitted the required command and pose evidence. The policy rejected it, so the model produced zero exact validated diagnoses that the rules missed. The [case scores](results-fresh-7b.json) retain the label, citation and runtime failures separately. The [raw ledger](raw-fresh-7b.jsonl) records all 40 attempts and the exact HTTP response bodies where available.

The evaluation used the publisher-pinned Q4_K_M checkpoint and llama.cpp `b13562` on an Intel CPU with eight inference threads and four slots. A pause between phases let the smaller-model run use the machine. The second phase used one calibration example outside the 40 locked cases to warm the shared prompt. Timeout records from the first phase stay in the data. Client p95 was **120.208 seconds** on this host. The scores file records the checkpoint hashes and runtime settings. [Model weights](https://huggingface.co/Qwen/Qwen2.5-7B-Instruct-GGUF/tree/bb5d59e06d9551d752d08b292a50eb208b07ab1f)

The [operator Q&A comparison](../qa_expanded/) evaluates a separate task. The model interprets the operator's wording and code calculates the answer from the chosen recording.

### Timeout follow-up

We retried the 12 requests that timed out with a 240-second client socket timeout. **All 12 returned**, and **one** produced the correct assessment with all required citations. Four returned the correct fault label. The responses took 98.6–214.2 seconds. [Follow-up scores](timeout-retry/retry-scores.json) · [Raw response ledger](timeout-retry/retry-raw.jsonl)

The retry command verifies the original request fingerprints, uses the same model with four slots, and runs the original grader. Cache state and request grouping varied between phases, so the follow-up describes the results on those 12 retries. The original 40-case scores remain the primary comparison.

```sh
trial=projects/incident_summaries/fresh_trial
python -m projects.incident_summaries.retry_fresh_timeouts \
  --lock "$trial/case-lock.json" \
  --original-ledger "$trial/raw-fresh-7b.jsonl" \
  --original-scores "$trial/results-fresh-7b.json" \
  --output-dir /tmp/rbb-fresh-timeout-retry --parallelism 4 --timeout 240
```

## Protocol and reproduction

1. The [`protocol.json`](protocol.json) pins the policy, feature extractor and timing evidence implementation at the cutoff release and records one random seed drawn before generating cases.
2. The generator creates five cases per assessment using a planar differential-drive simulator. It varies command direction, curvature, wheel geometry, actuator response, sampling intervals, noise and competing packet anomalies. The expected labels follow known simulator interventions or planned evidence unavailability. The model request contains the observation window and computed facts.
3. The [`case-lock.json`](case-lock.json) records all 40 case hashes and the existing model prompt and schema fingerprint before the first rule scoring. We scored the complete draw and kept every case. The raw corpus, including exact observed rows and separate oracle labels, is in [`corpus.jsonl`](corpus.jsonl).

The workspace reset removed the first result file. We recovered the protocol, lock and corpus byte for byte by matching their original SHA-256 digests, and replayed the frozen rules on those exact cases. The recovery replay reproduced the first-run counts and family breakdown above. The published per-case latency and scoring timestamp come from recovery.

This simulation changes dynamics and noise from the previous MuJoCo-derived suite while retaining the eight assessment categories. Some interventions overlap in the available observations because the policy receives neither the simulator parameters nor an independently calibrated motion reference. The numbers apply to these simulated cases. The balanced split does not estimate the frequency of real-world faults.

From the repository root, install the project dependencies and score a new output against the checked-in lock. The command refuses to replace an existing report. The score is deterministic. Timing depends on the machine.

```bash
python -m pip install -e .
python -m projects.incident_summaries.fresh_diagnostic_trial score --output /tmp/rbb-fresh-rule-reproduction.json
```

With the pinned model already served on `127.0.0.1:18767`, collect and grade a new set of replies on the same locked cases.

```bash
python -m projects.incident_summaries.diagnostic_stronger_eval \
  --lock projects/incident_summaries/fresh_trial/case-lock.json \
  --output-dir /tmp/rbb-fresh-7b --model qwen25-7b-q4km \
  --parallelism 4 --timeout 120 --max-tokens 40 --max-new-cases 40
```

For a phased run, start with `--max-new-cases 8` and reuse the same output directory with `--resume`. The collector reuses stored outcomes and runs only cases still missing from the archive.
