"""Benchmark telemetry fault detection against controlled MuJoCo replays."""

from argparse import ArgumentParser
from collections import defaultdict
from dataclasses import dataclass
import json
from random import Random


DROPOUT = "sequence_dropout"
LATE = "late_delivery"
DUPLICATE = "duplicate_packet"
FAULT_KINDS = (DROPOUT, LATE, DUPLICATE)
CASES = ("healthy", DROPOUT, LATE, DUPLICATE, "compound")
DELIVERY_BUDGET_NS = 50_000_000


@dataclass(frozen=True, slots=True)
class Packet:
    channel: str
    sequence: int
    sample_time_ns: int
    arrival_time_ns: int


@dataclass(frozen=True, slots=True)
class Fault:
    kind: str
    channel: str
    sequence: int


def replay_with_faults(recording: dict, case: str, seed: int) -> tuple[tuple[Packet, ...], set[Fault]]:
    """Inject known impairments and return observations with separate evaluator labels."""
    rng = Random(f"{seed}:{case}")
    channel_sequences: dict[str, list[int]] = defaultdict(list)
    for sample in recording["samples"]:
        channel_sequences[sample["channel"]].append(sample["sequence"])

    # Reserve each channel's first and last samples. This benchmark supplies neither
    # the expected first sequence nor the final sequence to either detector.
    channels = sorted(channel_sequences)
    internals = [(c, s) for c in channels for s in sorted(channel_sequences[c])[1:-1]]
    dropped: set[tuple[str, int]] = set()
    if case in (DROPOUT, "compound"):
        channel = rng.choice(channels)
        sequences = sorted(channel_sequences[channel])[1:-1]
        length = rng.randint(3, 9)
        start = rng.randrange(len(sequences) - length + 1)
        dropped = {(channel, s) for s in sequences[start:start + length]}

    present = [key for key in internals if key not in dropped]
    delayed = set(rng.sample(present, 4)) if case in (LATE, "compound") else set()
    on_time = [key for key in present if key not in delayed]
    duplicated = set(rng.sample(on_time, 3)) if case in (DUPLICATE, "compound") else set()
    expected = {
        Fault(kind, c, s)
        for kind, changed in ((DROPOUT, dropped), (LATE, delayed), (DUPLICATE, duplicated))
        for c, s in changed
    }

    packets = []
    for sample in recording["samples"]:
        channel, sequence = key = (sample["channel"], sample["sequence"])
        if key in dropped:
            continue
        # All scenarios include benign arrival jitter. Delayed packets cross the
        # 50 ms budget and can arrive after a later packet from the same channel.
        capture_ns = sample["sample_time_ns"]
        arrival_ns = sample["arrival_time_ns"] + rng.randint(0, 25_000_000)
        if key in delayed:
            arrival_ns += rng.randint(240_000_000, 360_000_000)
        packets.append(Packet(channel, sequence, capture_ns, arrival_ns))
        if key in duplicated:
            packets.append(Packet(channel, sequence, capture_ns, arrival_ns + 12_000_000))
    packets.sort(key=lambda packet: (packet.arrival_time_ns, packet.channel, packet.sequence))
    return tuple(packets), expected


def immediate_gap_alerts(packets: tuple[Packet, ...]) -> set[Fault]:
    """A streaming baseline that declares loss at the first forward sequence jump."""
    high_water: dict[str, int] = {}
    alerts = set()
    for packet in packets:
        latest = high_water.get(packet.channel, packet.sequence)
        for missing in range(latest + 1, packet.sequence):
            alerts.add(Fault(DROPOUT, packet.channel, missing))
        high_water[packet.channel] = max(latest, packet.sequence)
    return alerts


def reconciled_alerts(packets: tuple[Packet, ...], delivery_budget_ns: int) -> set[Fault]:
    """Classify faults at replay closure. Packets arrive in timestamp order."""
    first_arrival: dict[str, dict[int, Packet]] = defaultdict(dict)
    alerts = set()
    for packet in packets:
        arrivals = first_arrival[packet.channel]
        if packet.sequence in arrivals:
            alerts.add(Fault(DUPLICATE, packet.channel, packet.sequence))
        else:
            arrivals[packet.sequence] = packet

    for channel, arrivals in first_arrival.items():
        observed = sorted(arrivals)
        for current, following in zip(observed, observed[1:]):
            for missing in range(current + 1, following):
                alerts.add(Fault(DROPOUT, channel, missing))
        for sequence, packet in arrivals.items():
            if packet.arrival_time_ns - packet.sample_time_ns > delivery_budget_ns:
                alerts.add(Fault(LATE, channel, sequence))
    return alerts


@dataclass(slots=True)
class Counts:
    true_positives: int = 0
    false_positives: int = 0
    false_negatives: int = 0

    def update(self, actual: set[Fault], expected: set[Fault]) -> None:
        self.true_positives += len(actual & expected)
        self.false_positives += len(actual - expected)
        self.false_negatives += len(expected - actual)

    def as_dict(self) -> dict:
        predicted = self.true_positives + self.false_positives
        labeled = self.true_positives + self.false_negatives
        return {
            "true_positives": self.true_positives,
            "false_positives": self.false_positives,
            "false_negatives": self.false_negatives,
            "precision": self.true_positives / predicted if predicted else None,
            "recall": self.true_positives / labeled if labeled else None,
        }


def run_benchmark(first_seed: int, seed_count: int) -> dict:
    """Use one real simulator recording per seed and score five replay cases."""
    from robot_black_box.simulator import simulate

    counts = {
        detector: {kind: Counts() for kind in FAULT_KINDS}
        for detector in ("immediate_gap", "reconciled")
    }
    healthy_false_alarms = {detector: 0 for detector in counts}
    for seed in range(first_seed, first_seed + seed_count):
        recording = simulate(f"validation-{seed}", seed)
        for case in CASES:
            packets, expected = replay_with_faults(recording, case, seed)
            # Neither detector receives the fault labels, case name or seed.
            all_alerts = {
                "immediate_gap": immediate_gap_alerts(packets),
                "reconciled": reconciled_alerts(packets, DELIVERY_BUDGET_NS),
            }
            for detector, alerts in all_alerts.items():
                if case == "healthy":
                    healthy_false_alarms[detector] += len(alerts)
                for kind, record in counts[detector].items():
                    record.update(
                        {alert for alert in alerts if alert.kind == kind},
                        {fault for fault in expected if fault.kind == kind},
                    )
    return {
        "first_seed": first_seed,
        "seed_count": seed_count,
        "replays": seed_count * len(CASES),
        "cases": list(CASES),
        "delivery_budget_ms": DELIVERY_BUDGET_NS / 1_000_000,
        "detectors": {
            detector: {
                "healthy_false_alarms": healthy_false_alarms[detector],
                "by_fault": {kind: record.as_dict() for kind, record in by_fault.items()},
            }
            for detector, by_fault in counts.items()
        },
    }


def print_summary(report: dict) -> None:
    print(f"{report['replays']} replays | {report['seed_count']} seeds | delivery budget {report['delivery_budget_ms']:g} ms")
    print(f"{'Detector':<16} {'Fault':<18} {'TP':>4} {'FP':>4} {'FN':>4} {'Precision':>10} {'Recall':>8}")
    for detector, scores in report["detectors"].items():
        for kind, values in scores["by_fault"].items():
            precision = values["precision"]
            recall = values["recall"]
            precision_text = f"{precision:.1%}" if precision is not None else "n/a"
            recall_text = f"{recall:.1%}" if recall is not None else "n/a"
            print(
                f"{detector:<16} {kind:<18} {values['true_positives']:>4} "
                f"{values['false_positives']:>4} {values['false_negatives']:>4} "
                f"{precision_text:>10} {recall_text:>8}"
            )
        print(f"{detector} healthy false alarms: {scores['healthy_false_alarms']}")


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=42, help="first simulator seed")
    parser.add_argument("--seeds", type=int, default=12, help="number of consecutive simulator seeds")
    parser.add_argument("--json", action="store_true", help="emit the full report as JSON")
    args = parser.parse_args()
    if not 1 <= args.seeds <= 64:
        parser.error("--seeds must be between 1 and 64")
    if args.seed < 0 or args.seed + args.seeds - 1 > 2**53 - 1:
        parser.error("all simulator seeds must be between 0 and 2^53 - 1")
    try:
        report = run_benchmark(args.seed, args.seeds)
    except ModuleNotFoundError as error:
        if error.name != "mujoco":
            raise
        parser.exit(1, "Install the simulator first with: python -m pip install '.[simulation]'\n")
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print_summary(report)


if __name__ == "__main__":
    main()
