# Fresh operator Q&A holdout

The frozen rules scored **12/30** and the pipeline with Qwen2.5-7B-Instruct Q4_K_M and rule fallback scored **25/30** on 30 new questions across five independently seeded MuJoCo recordings. Both paths correctly declined all six questions that could not be answered from the recordings, including all three forecasts.

The questions were written for synthetic recordings. Production routing and its prompts were frozen before the questions were authored or scored. The protocol locked 24 answerable questions and six abstentions. The same scoring checks applied to both paths, including the operation, channel, time window, fact values, and cited source rows. All 30 locked cases remain in the denominator.

| Outcome | Rules only | Model-assisted |
| --- | ---: | ---: |
| All correct outcomes | 12/30 | 25/30 |
| Correct cited answers | 6/24 | 19/24 |
| Correct abstentions | 6/6 | 6/6 |
| Forecast questions correctly declined | 3/3 | 3/3 |

The assisted path added 13 correct outcomes and did not regress any rules-only success. In `fresh-qa-03`, it recognized a question about late left-wheel readings and cited `R380`, sequence 24, which arrived 73 ms after capture. The five assisted misses were two timeouts, one returned response that led to the wrong answer status, and two returned responses that selected the wrong operation or time window.

| Recording | Rules only | Model-assisted |
| --- | ---: | ---: |
| `fresh-oblique` | 1/6 | 4/6 |
| `fresh-reverse-hold` | 4/6 | 6/6 |
| `fresh-long-coast` | 3/6 | 4/6 |
| `fresh-stop-pivot` | 2/6 | 5/6 |
| `fresh-corridor-retreat` | 2/6 | 6/6 |

The archived run used two concurrent requests and a 120-second client timeout. Five questions were resolved before inference. Of the 25 model requests, 23 returned HTTP 200 and two timed out. Nearest-rank p95 client latency was 120.108 s across all attempted requests and 77.726 s over the 23 returned responses. The lower returned-response percentile excludes timeouts and has a different denominator.

The original **28/30** on a different holdout and the **29/30** replay after the forecast fix remain separate results. The fresh set uses different recordings and operator wording. Its score does not isolate a change in model quality. [Earlier evaluation and regression history](../qa_expanded/)

## Recovered evidence

The full [raw checkpoint](results-qwen25-7b.jsonl.gz) contains the manifest fingerprint, all 30 questions and grades, per-case references, both answer paths, and the 23 returned response bodies. An independent re-score of the archived answers against their embedded reference values and source rows matched all 30 grades in both paths. All 30 serialized row fingerprints and all 23 response-body fingerprints matched.

- Pre-run manifest SHA-256 recorded in the checkpoint is `435eaa3d5b359a455375dbfae33a1bfdeb104f734051db1e1ada03c819509183`.
- Recovered checkpoint SHA-256 is `b670fe1a41ddadf09d6f34819cf37a2231d58076ac60c1b220990674d6cd3fcf`.

The original source corpus and protocol files were not recovered after the workspace reset. The checkpoint supports inspection and re-scoring of the recorded cases. Reproducing the full run from raw rover recordings requires the original locked inputs.

The archive is gzip-compressed. The checkpoint checksum above applies to the decompressed JSONL bytes.

## Verify the datasets and export the release archive

From the repository root, install the pinned simulation dependency and run the verifier.

```sh
python -m pip install '.[simulation]'
python -m scripts.verify_operator_datasets
python -m scripts.verify_operator_datasets --release robot-black-box-operator-qa-evidence.zip
```

The verifier regenerates the six earlier expanded recordings and their question bank from the repository's seeded scenarios. It checks the recording bytes, per-recording fingerprints, and exact question-bank file against the original lock. It also verifies the fresh checkpoint as an archive of recorded outcomes, with checks for all 30 cases, saved answers, and returned response bodies. The fresh raw recordings remain unavailable.

The release ZIP contains both surviving datasets and `SHA256SUMS` for every data file in the ZIP. Run `sha256sum -c SHA256SUMS` from the extracted directory to verify it.
