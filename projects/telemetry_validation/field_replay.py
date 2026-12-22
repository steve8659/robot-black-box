"""Measure logged telemetry gaps using recorded UTIAS MR.CLAM timestamps."""

import json
from argparse import ArgumentParser
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from math import ceil
from pathlib import Path

from .grace_window import GRACE_MS, MS

# The dataset documents a 67 Hz average logging rate for these streams.
NOMINAL_INTERVAL_MS = 15
DEADLINES_MS = (NOMINAL_INTERVAL_MS, *(NOMINAL_INTERVAL_MS + grace for grace in GRACE_MS))


def percentile_ms(intervals_ns: Sequence[int], percentile: int) -> float:
    return intervals_ns[ceil(len(intervals_ns) * percentile / 100) - 1] / MS


def summarize_deadline(intervals_ns: Sequence[int], deadline_ms: int) -> dict:
    deadline_ns = deadline_ms * MS
    overruns = [interval - deadline_ns for interval in intervals_ns if interval > deadline_ns]
    return {
        "deadline_ms": deadline_ms,
        "staleness_alerts": len(overruns),
        "seconds_stale_before_next_row": round(sum(overruns) / 1_000_000_000, 6),
    }


def analyze(path: Path) -> dict:
    raw = path.read_bytes()
    first = previous = None
    intervals_ns = []
    for line_no, line in enumerate(raw.splitlines(), start=1):
        fields = line.partition(b"#")[0].split()
        if not fields:
            continue
        try:
            if len(fields) != 3:
                raise ValueError("expected timestamp, forward velocity, and angular velocity")
            timestamp = Decimal(fields[0].decode("ascii"))
            if not timestamp.is_finite() or not 0 <= timestamp < 10**12:
                raise ValueError("invalid timestamp")
            stamp_ns = int(timestamp * 1_000_000_000)
            if previous is not None and stamp_ns < previous:
                raise ValueError("timestamps must stay in acquisition order")
        except (InvalidOperation, ValueError) as error:
            raise ValueError(f"{path.name} row {line_no}: {error}") from error
        if previous is None:
            first = stamp_ns
        else:
            intervals_ns.append(stamp_ns - previous)
        previous = stamp_ns
    if first is None or previous is None or not intervals_ns:
        raise ValueError(f"{path.name} must have at least two timestamped observations")
    sorted_ns = sorted(intervals_ns)
    return {
        "dataset": path.parent.name,
        "recording": path.name,
        "source_sha256": sha256(raw).hexdigest(),
        "observations": len(intervals_ns) + 1,
        "elapsed_seconds": (previous - first) / 1_000_000_000,
        "equal_timestamp_pairs": sorted_ns.count(0),
        "logged_gap_ms": {f"p{p}": percentile_ms(sorted_ns, p) for p in (50, 95, 99, 100)},
        "watchdogs": [summarize_deadline(intervals_ns, deadline) for deadline in DEADLINES_MS],
    }


def report(paths: Sequence[Path]) -> dict:
    recordings = [analyze(path) for path in paths]
    return {
        "source": "UTIAS Multi-Robot Cooperative Localization and Mapping Dataset",
        "clock": "logged observation timestamps only",
        "nominal_interval_ms": NOMINAL_INTERVAL_MS,
        "watchdog_scope": "staleness between consecutive logged records",
        "recordings": recordings,
        "totals": {
            "observations": sum(row["observations"] for row in recordings),
            "recording_hours": round(sum(row["elapsed_seconds"] for row in recordings) / 3600, 6),
            "watchdogs": [
                {
                    "deadline_ms": deadline,
                    "staleness_alerts": sum(row["watchdogs"][index]["staleness_alerts"] for row in recordings),
                    "seconds_stale_before_next_row": round(sum(
                        row["watchdogs"][index]["seconds_stale_before_next_row"] for row in recordings
                    ), 6),
                }
                for index, deadline in enumerate(DEADLINES_MS)
            ],
        },
    }


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("recordings", nargs="+", type=Path, help="UTIAS RobotN_Odometry.dat files")
    parser.add_argument("--output", type=Path, help="Write the measured JSON report to a file.")
    args = parser.parse_args()
    try:
        rendered = json.dumps(report(args.recordings), indent=2, allow_nan=False) + "\n"
    except (OSError, ValueError) as error:
        parser.error(str(error))
    if args.output is None:
        print(rendered, end="")
    else:
        args.output.write_text(rendered, encoding="utf-8")


if __name__ == "__main__":
    main()
