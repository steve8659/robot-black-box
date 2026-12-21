# Cross-signal incident benchmark

This benchmark asked whether a rover moved as commanded, its sensors disagreed, or the recording was too incomplete to tell. It extended the earlier timing-only summary, which detects missing, late, and repeated readings. The cross-signal methods used the drive commands, left and right wheel rates, pose, yaw, and transport observations from the same time window.

The 32 original evaluation cases now serve as a regression suite. They share the scenario families and evidence design used to build the cross-signal rules. The original 32/32 measures performance on that suite. The [fresh trial](fresh_trial/README.md) freezes the rules first and uses a separate randomized generator. The [original-corpus rerun](LEGACY_REPLAY.md) preserves the restored measurement evidence from new model calls.

## Results

| Method | Correct assessments on original cases | Exact cited answers accepted by policy | p95 |
| --- | ---: | ---: | ---: |
| Original timing-only rule, projected to triage | 4/32 | 0/32 | 0.585 ms |
| Cross-signal rules | 32/32 | 32/32 | 0.029 ms |
| Qwen2.5-1.5B-Instruct, Q4_K_M | 4/32 | 0/32 | 28.172 s |
| Qwen2.5-3B-Instruct, Q4_K_M | 4/32 | 0/32 | 61.936 s |

The cross-signal rules also passed all 12 development cases. Both models returned 32 responses during the final phased run. The rules produced all of the validated diagnoses on this benchmark, so the results support the rule-based assessment as the default. Hardware and electricity were unmetered. Hosted inference fees were $0.

The table and failure counts below were recovered from recorded output of the original run. Its machine-readable report and raw predictions were lost in the workspace reset. The [rerun](LEGACY_REPLAY.md) records fresh responses to the same 32 cases with the original model checkpoints and prompts.

## Model failures

| Failure in the 32 original evaluation cases | 1.5B | 3B |
| --- | ---: | ---: |
| Request timed out in the final run | 0 | 0 |
| Repeated citation IDs prevented parsing | 0 | 2 |
| Policy rejected an unsupported assessment | 28 | 22 |
| Policy rejected missing supporting citations | 4 | 8 |
| Exact label and acceptable citations | 0 | 0 |

The 1.5B model selected low drive response in all 32 cases and gave one citation per answer. The 3B model selected normal motion in 31 cases and a transport gap in one. The 3B phase returned 30 parseable answers after the two duplicate-citation failures. The evaluators used labels and allowed support sets separately from the observation policy. A relevant citation can still leave the answer without all of the evidence it needs. Published numeric values come from code, which attaches the original readings after validation.

The prior six-case experiment was a separate summary generation task. Grounded 1.5B Qwen passed the healthy, dropout, and sparse cases. Its late-delivery, duplicate, and compound requests each reached the 90-second deadline before returning a structured response. Those three failures were timeouts. [Earlier six-case experiment](results-local-qwen.json)

### Examples that use multiple signals

- **Held-out 09.** A single missing IMU reading, one late arrival, and one repeat coincided with normal wheel and position motion. The timing-only rule raised a gap alert. The cross-signal rule treated the single missing reading as incidental and classified normal motion. The 3B model picked the same class but omitted the pose citation needed to accept it (`CRLT`).
- **Held-out 14.** Motion signals agreed, while three readings were missing. The cross-signal rule classified a material transport gap. The 3B model chose normal motion (`CLRIT`).
- **Held-out 15.** Pose coverage was too sparse for a cross-signal conclusion. The rule reported insufficient evidence. The 3B model chose a transport gap and cited only the transport observation (`T`).
- **Held-out 16.** Both wheel observations were slow while usable pose readings indicated motion. The cross-signal rule reported an ambiguous response. The 3B model chose normal motion and cited only the command (`C`).

## Experimental protocol

1. Start from MuJoCo 3.3.7 rover simulations. Generate 12 development cases from seeds 121–132 and 32 held-out cases from disjoint seeds 8201–8232. The held-out split uses four variants of each of eight assessment families. The families were normal motion, expected stop, low drive response, traction or pose disagreement, asymmetric drive response, transport gap, insufficient evidence, and ambiguous response. Sixteen held-out cases added noise, outliers, missing observations, or competing transport faults.
2. Apply controlled changes to each aligned window and record the injected mechanism separately from the expected observable assessment. Use bounded medians for command, encoder, and yaw state, adjacent pose samples for speed, and sequence gaps, late arrivals, and repeats for transport evidence. Keep family, case ID, seed, injected mechanism, and expected labels outside the model request. Inputs have the window and fact rows with ID, signal, state, value, and unit. Code retains source IDs for verification. The material gap class requires at least two missing readings and corroborated normal motion.
3. Freeze the corpus, assessment prompt, and response schema before looking at any held-out candidates. Send the same case evidence to each model. Request a compact JSON object containing the assessment alias and concatenated evidence IDs, such as `{"a":"low","c":"CLRP"}`. Score the original rule projected into triage, the cross-signal rule, and the two models before any fallback.
4. Report label correctness, exact allowed citation-set matching, runtime policy acceptance, and end-to-end candidate latency separately. Check that IDs exist and cover the evidence required for the selected assessment. The known observation labels and usable evidence took precedence over a claim about the underlying physical cause. The held-out cases measure new variants of the same eight families. Generalization to unseen families and field faults remains unmeasured.
5. Use llama.cpp build `b13562` at `d0a75b311` on CPU. Evaluate one active model phase at a time with six threads, four concurrent requests, context size 8192 with unified KV cache, temperature 0, 40 maximum output tokens, and a 90-second request deadline. A separate cold pilot sent four requests to each model concurrently under a 45-second deadline. All eight timed out. The phased run kept the frozen prompt and corpus. Model p95 includes request and inference time including any slot wait. The two rule latencies exclude the shared simulation and evidence construction stage. [llama.cpp release](https://github.com/ggml-org/llama.cpp/releases/tag/b13562)

| Checkpoint | Pinned revision | SHA-256 of Q4_K_M GGUF |
| --- | --- | --- |
| [Qwen2.5-1.5B-Instruct](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/tree/dd26da440ef0330c47919d1ecae0966d24022222) | `dd26da440ef0330c47919d1ecae0966d24022222` | `6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e` |
| [Qwen2.5-3B-Instruct](https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF/tree/7dabda4d13d513e3e842b20f0d435c732f172cbe) | `7dabda4d13d513e3e842b20f0d435c732f172cbe` | `626b4a6678b86442240e33df819e00132d3ba7dddfe1cdc4fbb18e0a9615c62d` |

The 3B checkpoint was used for local non-commercial evaluation under its Qwen Research License. The recorded SHA-256 of the held-out manifest file was `13e2d7c3942adb5a150e28ae44fcb6ac6f30dc86daab06d2096f2ba733c623ed`. The recorded digest of the prompt and schema was `3ae0315d6db3fa5ed5d35acec586108789c978d345c7423f99000e7fd766cf39`.

## Reproduce

Run from the repository root with Python 3.12 or later. The rule gate uses no model or network after dependencies are installed.

```sh
python -m pip install '.[simulation,test]' 'mujoco==3.3.7'
mkdir -p dist
python -m projects.incident_summaries.diagnostic_evaluate --split all \
  --manifest dist/diagnostic-all-manifest.json --checkpoint dist/rules-only.json \
  --output dist/diagnostic-rules.json --gate-rules
```

For each pinned model separately, start the same loopback llama.cpp server. Use `MODEL_NAME=small` and the 1.5B file in the first phase, then stop the server and use `MODEL_NAME=large` and the 3B file in the second phase.

```sh
llama-server -m "$GGUF_PATH" --alias "$MODEL_NAME" --host 127.0.0.1 --port 18765 \
  -c 8192 -t 6 -tb 6 -ngl 0 -np 4 --kv-unified --no-context-shift --reasoning off --no-ui
```

Run the collector during each phase. Both calls use the same held-out manifest. Scoring merges the two completed checkpoint files and reports the development rules and held-out comparisons.

```sh
python -m projects.incident_summaries.diagnostic_evaluate --split heldout \
  --manifest dist/diagnostic-holdout-manifest.json --checkpoint "dist/$MODEL_NAME.json" \
  --model "$MODEL_NAME" "$MODEL_NAME" http://127.0.0.1:18765/v1 \
  --parallelism 4 --timeout 90 --max-tokens 40 --collect-only

python -m projects.incident_summaries.diagnostic_evaluate --split all \
  --manifest dist/diagnostic-all-manifest.json --checkpoint dist/small.json \
  --additional-checkpoint dist/large.json --output dist/diagnostic-comparison.json --gate-rules
```
