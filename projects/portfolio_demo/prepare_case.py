"""Extract portfolio demo props from a Robot Black Box offline replay."""

import argparse
import json
from math import hypot
from pathlib import Path
import re

NS = 1_000_000_000


def prepare(html: str, healthy_id: str, incident_id: str) -> dict:
    match = re.search(r'<script id="preview-recordings" type="application/json">(.+?)</script>', html, re.S)
    if match is None:
        raise ValueError("The replay is missing its embedded recordings")
    recordings = {run["run_id"]: run for run in json.loads(match[1])}
    healthy, incident = recordings[healthy_id], recordings[incident_id]
    if any(healthy[key] != incident[key] for key in ("scenario", "seed")):
        raise ValueError("Choose a reference recording with the same route and seed")

    summary = incident["incident_summary"]
    gap = next(
        claim for claim in summary["summary"]["claims"]
        if claim["kind"] == "sequence_dropout" and claim["channel"] == "imu"
    )
    readings = {reading["id"]: reading for reading in summary["readings"]}
    before, after = sorted(
        (readings[citation] for citation in gap["citation_ids"]), key=lambda row: row["sample_time_ns"],
    )
    first_missing = gap["first_sequence"]
    last_missing = gap["last_sequence"]
    received = {
        run["run_id"]: {sample["sequence"]: sample["sample_time_ns"] for sample in run["samples"]
                        if sample["channel"] == "imu"}
        for run in (healthy, incident)
    }
    expected = received[healthy_id]
    seen = received[incident_id]
    missing = set(range(first_missing, last_missing + 1))
    if (
        not missing <= expected.keys() or missing & seen.keys() or len(missing) != gap["count"]
        or before["sequence"] != first_missing - 1 or after["sequence"] != last_missing + 1
        or not before["sample_time_ns"] == expected[before["sequence"]] == seen[before["sequence"]]
        or not after["sample_time_ns"] == expected[after["sequence"]] == seen[after["sequence"]]
    ):
        raise ValueError("The two recordings do not support the reported gap")

    poses = {sample["sample_time_ns"]: sample["values"] for sample in incident["samples"] if sample["channel"] == "pose"}
    start, end = (poses[row["sample_time_ns"]] for row in (before, after))
    return {
        "projectName": "Robot Black Box",
        "repo": "github.com/steve8659/robot-black-box",
        "hero": {"file": "rover.mp4", "startSeconds": 2.8},
        "evidence": {"file": "cited-readings.png", "kind": "image"},
        "telemetry": {
            "incidentId": incident_id,
            "healthyId": healthy_id,
            "seed": incident["seed"],
            "referenceSeconds": sorted(t / NS for t in expected.values()),
            "incidentSeconds": sorted(t / NS for t in seen.values()),
            "gap": {
                "firstSequence": first_missing,
                "lastSequence": last_missing,
                "missing": len(missing),
                "startSeconds": expected[first_missing] / NS,
                "resumeSeconds": after["sample_time_ns"] / NS,
                "brackets": [
                    {"id": row["id"], "sequence": row["sequence"], "seconds": row["sample_time_ns"] / NS}
                    for row in (before, after)
                ],
                "displacementMeters": round(hypot(end["x_m"] - start["x_m"], end["y_m"] - start["y_m"]), 4),
            },
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("replay", type=Path)
    parser.add_argument("--healthy", default="run-001")
    parser.add_argument("--incident", default="run-002")
    parser.add_argument("--output", type=Path, default=Path("case.json"))
    args = parser.parse_args()
    try:
        props = prepare(args.replay.read_text(encoding="utf-8"), args.healthy, args.incident)
    except (KeyError, OSError, StopIteration, ValueError) as error:
        parser.error(f"Cannot extract the incident case: {error or 'no cited IMU gap'}")
    args.output.write_text(json.dumps(props, indent=2, allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
