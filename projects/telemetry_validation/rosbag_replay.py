"""Replay original ROS1 sequence numbers and recorder clocks through the fault detector."""

import json
from argparse import ArgumentParser
from collections import Counter
from collections.abc import Sequence
from hashlib import file_digest, sha256
from pathlib import Path

from .benchmark import DELIVERY_BUDGET_NS, DROPOUT
from .grace_window import FAULT_KINDS, GRACE_MS, MS, ReplayPacket, timed_alerts

SUPPORTED_TYPES = {"sensor_msgs/msg/Imu", "nav_msgs/msg/Odometry"}
MAX_SEQUENCE_JUMP = 10_000
SECOND_NS = 1_000_000_000


def read_bag(path: Path, topics: Sequence[str]) -> tuple[tuple[ReplayPacket, ...], int]:
    """Keep each ROS1 publisher connection in its own sequence space."""
    from rosbags.highlevel import AnyReader

    if path.suffix != ".bag" or not path.is_file():
        raise ValueError(f"expected a ROS1 .bag file: {path}")
    with AnyReader([path]) as reader:
        connections = [
            conn for conn in reader.connections
            if conn.msgtype in SUPPORTED_TYPES and conn.msgcount and (not topics or conn.topic in topics)
        ]
        counts = Counter(conn.topic for conn in connections)
        if not counts or set(topics) - counts.keys():
            raise ValueError(f"{path.name} is missing a selected IMU or odometry topic")
        high_water: dict[str, int] = {}
        lowest: dict[str, int] = {}
        packets = []
        for conn, receipt_ns, raw in reader.messages(connections=connections):
            name = conn.topic if counts[conn.topic] == 1 else f"{conn.topic}#{conn.id}"
            header = reader.deserialize(raw, conn.msgtype).header
            seq = header.seq
            stamp_ns = header.stamp.sec * SECOND_NS + header.stamp.nanosec
            if stamp_ns <= 0 or abs(seq - high_water.get(name, seq)) > MAX_SEQUENCE_JUMP:
                raise ValueError(f"{path.name} {name} has an invalid stamp or a sequence discontinuity at {seq}")
            high_water[name] = max(seq, high_water.get(name, seq))
            lowest[name] = min(seq, lowest.get(name, seq))
            packets.append(ReplayPacket(name, seq, stamp_ns, receipt_ns, sha256(raw).digest()))

        constant = sorted(name for name, seq in lowest.items() if seq == high_water[name])
        if constant:
            raise ValueError(f"{path.name} has no changing sequence numbers on {', '.join(constant)}")
        return tuple(packets), reader.end_time


def analyze_bag(path: Path, topics: Sequence[str] = ()) -> dict:
    packets, close_ns = read_bag(path, topics)
    received = {(packet.channel, packet.sequence) for packet in packets}
    packet_counts = Counter(packet.channel for packet in packets)
    before_source = Counter(packet.channel for packet in packets if packet.arrival_time_ns < packet.source_time_ns)
    with path.open("rb") as bag:
        digest = file_digest(bag, "sha256").hexdigest()

    def summarize(grace: int | None) -> dict:
        detection = timed_alerts(packets, close_ns, grace)
        alerts = Counter((fault.channel, fault.kind) for fault in detection.alerts)
        recovered = Counter(
            fault.channel for fault in detection.alerts
            if fault.kind == DROPOUT and (fault.channel, fault.sequence) in received
        )
        flushed = Counter(fault.channel for fault in detection.flushed_at_close)
        return {
            channel: {
                **{kind: alerts[channel, kind] for kind in FAULT_KINDS},
                "sequence_alerts_with_receipt_by_close": recovered[channel],
                "sequence_alerts_flushed_at_close": flushed[channel],
            }
            for channel in sorted(packet_counts)
        }

    windows = {"immediate_gap": 0, **{f"grace_{ms}_ms": ms for ms in GRACE_MS}, "replay_close": None}
    return {
        "file": path.name,
        "source_sha256": digest,
        "observed_seconds": round((close_ns - packets[0].arrival_time_ns) / SECOND_NS, 6),
        "topics": {
            name: {"received": count, "receipt_before_source_stamp": before_source[name]}
            for name, count in sorted(packet_counts.items())
        },
        "detectors": {method: {"grace_ms": grace, "by_topic": summarize(grace)} for method, grace in windows.items()},
    }


def report(paths: Sequence[Path], topics: Sequence[str] = ()) -> dict:
    return {
        "clock": {"source": "ROS1 header.stamp", "receipt": "rosbag record time"},
        "delivery_budget_ms": DELIVERY_BUDGET_NS / MS,
        "recordings": [analyze_bag(path, topics) for path in paths],
    }


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("bags", nargs="+", type=Path)
    parser.add_argument("--topic", action="append", default=[], help="Replay this IMU or odometry topic; repeat as needed.")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        rendered = json.dumps(report(args.bags, args.topic), indent=2, allow_nan=False) + "\n"
    except ImportError:
        parser.error("Install optional ROS dependencies with python -m pip install '.[ros]'.")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    if args.output is None:
        print(rendered, end="")
    else:
        args.output.write_text(rendered, encoding="utf-8")


if __name__ == "__main__":
    main()
