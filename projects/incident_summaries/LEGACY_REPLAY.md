# Original 32-case rerun

This rerun checks whether equal scores came from the same recordings. It preserves the model replies so a reviewer can verify each classification and citation.

The original prompt and case manifest hashes match. The raw files capture new requests to the same pinned model weights. This old suite has been evaluated before. The [fresh trial](fresh_trial/README.md) measures the frozen cross-signal rules separately.

| Method | Correct assessment | Accepted with citations | Correct case IDs | Overlap with timing rule |
| --- | ---: | ---: | --- | ---: |
| Original timing rule | 4/32 | 0/32 | `heldout-06`, `heldout-14`, `heldout-22`, `heldout-30` | Baseline |
| Qwen2.5 1.5B | 4/32 | 0/32 | `heldout-03`, `heldout-11`, `heldout-19`, `heldout-27` | 0 |
| Qwen2.5 3B | 3/32 | 0/32 | `heldout-09`, `heldout-17`, `heldout-25` | 0 |

The three sets of correctly classified cases are pairwise disjoint. Qwen2.5 1.5B returned 32/32 candidates with 0 timeouts. Its client p95 was 87.833 seconds. Qwen2.5 3B returned 27/32 candidates with 5 timeouts. Its client p95 was 90.105 seconds.

The 1.5B phase started cold. The 3B runtime received one unscored development prompt before the replay. Both model phases used a 90-second deadline for each scored case. Treat the latencies as observations of these runs.

An earlier complete 3B replay classified the four normal-motion cases correctly. Its case set was `heldout-01`, `heldout-09`, `heldout-17`, and `heldout-25`, also disjoint from the timing baseline. In the archived replay above, `heldout-01` was one of the five requests that timed out.

## Evidence and reproduction

Each row in the raw files records the exact HTTP body before parsing in `http.body_base64` and its integrity digest in `http.body_sha256`. The score file lists the regenerated case manifest, expected labels, candidate acceptance, and case IDs in common. Inference used synthetic simulation data and a local CPU endpoint. Hosted inference fees were $0. Hardware and electricity were unmetered. [1.5B raw responses](legacy32-small-raw.jsonl) · [3B raw responses](legacy32-large-raw.jsonl) · [Scored cases](legacy32-replay-score.json) · [Earlier run](DIAGNOSTIC_BENCHMARK.md)

Use Python 3.12 or later, install `.[simulation,test]`, and download the pinned llama.cpp build and model weights described in the earlier report. Run the two phases separately with `MODEL_NAME=small` for the 1.5B checkpoint and `MODEL_NAME=large` for 3B.

```sh
llama-server -m "$GGUF_PATH" --alias "$MODEL_NAME" --host 127.0.0.1 --port 18765 \
  -c 8192 -t 6 -tb 6 -ngl 0 -np 4 --kv-unified --no-context-shift --reasoning off --no-ui
```

For the 3B phase, send one unscored development question before the benchmark.

```sh
python - <<'PY'
from pathlib import Path
from projects.incident_summaries.diagnostic_archive import ArchivingDiagnosticClient
from projects.incident_summaries.diagnostic_cases import iter_cases

client = ArchivingDiagnosticClient('http://127.0.0.1:18765/v1', 'large', timeout=120,
                                   archive_dir=Path('dist/legacy32-warmup'))
client.complete_case(next(iter_cases('dev')))
PY
```

```sh
mkdir -p dist
python -m projects.incident_summaries.diagnostic_archive \
  --manifest dist/legacy32-manifest.json --checkpoint "dist/$MODEL_NAME.json" \
  --archive "dist/raw-$MODEL_NAME" --model "$MODEL_NAME" "$MODEL_NAME" http://127.0.0.1:18765/v1 \
  --parallelism 4 --timeout 90 --max-tokens 40
```

After both phases, score and compare the correct case IDs.

```sh
python -m projects.incident_summaries.diagnostic_archive \
  --manifest dist/legacy32-manifest.json --checkpoint dist/small.json \
  --additional-checkpoint dist/large.json --report dist/legacy32-replay.json
```
