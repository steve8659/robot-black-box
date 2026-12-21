# Frozen diagnostic rules on 40 fresh cases

We froze the existing diagnosis rules and ran them on 40 newly simulated recordings. The frozen cross-signal rules correctly diagnosed and cited 26 of 40 cases.

| Method | Correct assessment | Exact assessment and citations | Passed its evidence policy |
| --- | ---: | ---: | ---: |
| Original timing-only projection | 5/40 | 0/40 | 0/40 |
| Frozen cross-signal rules | 26/40 | 26/40 | 40/40 |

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
