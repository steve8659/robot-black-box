# System card · Grounded Incident Summaries

## Intended use

Use the rule-first incident summary to review a completed simulated rover run. Use operator Q&A to ask bounded questions about what was observed in one recording, such as missing packet sequences, late arrivals, or net pose displacement. Both workflows are for retrospective investigation and simulation development. Forecasting, cause attribution, and live robot control are outside their scope. [Operator guide](OPERATOR_QA.md) · [Diagnosis benchmark](fresh_trial/README.md)

## How answers are grounded

The Q&A router can use deterministic rules or a local model to choose a supported operation and channel. The model receives the question and operation schema. Python keeps the telemetry local, calculates the measurements from the cited rows, and validates the calculated facts and citations before rendering the answer. The default run-diagnosis policy is deterministic. Its frozen 40-case trial scored 26/40 exact diagnoses with citations. The 7B model scored 3/40 overall and 3/28 on returned responses in the same trial. [Q&A implementation](operator_qa.py) · [Diagnosis results](fresh_trial/README.md)

## Abstention and known failure modes

- A request can be declined if it asks for a forecast, a cause, an unavailable sensor, an out-of-bounds time window, or a measurement the selected recording cannot support. The forecast guard runs before both Q&A routing modes. For wording outside the guard's recognized patterns, the router and evidence checks can still abstain. [Scope and answer logic](operator_qa.py)
- In the original holdout, `qa-24` asked how far the rover would move after the recording stopped. Both modes answered with a historical pose displacement. Its citations were correct for the past measurement and the answer was wrong for the question. [Recorded failure](qa_expanded/README.md#examples-from-the-holdout)
- Indirect wording can still be missed. In `qa-31`, the rules and the model-assisted path abstained on an answerable question about missing pose observations. [Per-question report](qa_expanded/results-qwen25-7b.json)
- A gap requires observed sequence boundaries. Leading and trailing missing packets can be invisible, and a movement answer reports net displacement between observed poses. Continuous movement requires additional evidence. [Evidence contract](OPERATOR_QA.md#evidence-contract)

## Fresh held-out benchmark

On 30 new questions across five simulated recordings, the model-assisted path scored **25/30** and the rules-only path scored **12/30**. Both correctly declined all six questions that could not be answered. The model returned 23 of 25 requests. Client p95 across all 25 attempted requests was 120.108 seconds, including two timeouts. [Fresh benchmark and raw traces](qa_fresh/README.md)

## Original held-out benchmark

Portfolio evaluation authors wrote and froze 36 questions before running the router. Six questions came from a development recording and 30 came from five different held-out recordings. The recordings share one MuJoCo rover asset and use seeded variants with scripted motion and injected packet faults. Scores check the requested operation, channel, time window, every claimed value, and the required citations or abstention. [Preregistered protocol](qa_expanded/protocol.json) · [Question and oracle source](qa_expanded_cases.py)

| Configuration | Correct outcomes | p95 latency | Cost per question |
| --- | ---: | ---: | --- |
| Local CPU, rules only | 19/30 | Unmeasured in this comparison | Unmeasured |
| Local CPU, quantized Qwen2.5-7B-Instruct Q4_K_M, with rule fallback | 28/30 | 76.0 s for 28 model calls | Unmeasured |
| GPU, same checkpoint and routing logic | Unmeasured | Unmeasured | Unmeasured |
| Hosted routing API | Unmeasured | Unmeasured | Unmeasured |

The measured model run used llama.cpp `b13562` on an Intel Xeon Platinum 8370C, eight CPU threads, two request slots, and a 120-second client timeout. All 28 held-out model requests returned, including one route rejected by validation. Both modes correctly abstained on 5/6 expected abstentions. The p95 applies to model calls. The correctness rate includes all 30 cases, including fallback and abstention. [Benchmark settings and raw results](qa_expanded/README.md)

The results describe this simulator corpus. Each of the five recordings supplied six related questions. Dropping one recording at a time gives 14–17 correct out of 24 for rules and 22–23 correct out of 24 for the assisted path. This range describes sensitivity to the recordings in the benchmark. An inference interval for real operator performance would require independently sampled recordings and questions.

## Forecast regression replay

Replaying the same inspected 30 questions with the forecast guard gave 20/30 for rules and 29/30 for the assisted path. `qa-24` is the only changed outcome. Both modes abstain before the model can be called. The replay reused recorded model responses for the other assisted cases and took no new inference measurements. The original 19/30 and 28/30 remain the held-out results. [Offline replay command](replay_operator_qa.py)

## Latency and next measurements

The measured 76.0-second CPU p95 limits interactive use. Record end-to-end latency and model-call p95 separately, with the same question mix, concurrency, warm-up, and timeout for each configuration. Compare the current CPU checkpoint against the same checkpoint with GPU offload, then benchmark a hosted router with synthetic questions. Measure local resource cost on the test host and hosted cost from actual usage and rates. Use independently authored questions on fresh recordings to test whether improvements generalize. [Existing benchmark command](qa_expanded/README.md#reproduce-the-original-evaluation)
