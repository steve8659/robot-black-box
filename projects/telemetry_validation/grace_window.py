"""Sweep loss-alert grace periods against harder, matched telemetry replays."""

from argparse import ArgumentParser
from collections import Counter
from dataclasses import dataclass, field
from heapq import heappop, heappush
import json
from random import Random

from .benchmark import DELIVERY_BUDGET_NS, DROPOUT, DUPLICATE, LATE, Counts, Fault


MS = 1_000_000
FOLLOWUP_NS = 2_000 * MS
CONFLICT = "conflicting_duplicate"
FAULT_KINDS = (DROPOUT, LATE, DUPLICATE, CONFLICT)
SCENARIOS = ("healthy", "reordering", "clock_skew", "burst_loss", "very_late", "changed_duplicates", "mixed")
GRACE_MS = (50, 200, 1_000, 5_000)
Payload = tuple[tuple[str, float], ...] | bytes
PacketKey = tuple[str, int]


@dataclass(frozen=True, slots=True)
class ReplayPacket:
    channel: str
    sequence: int
    source_time_ns: int
    arrival_time_ns: int
    payload: Payload


@dataclass(frozen=True, slots=True)
class Replay:
    packets: tuple[ReplayPacket, ...]
    close_ns: int
    capture_ns: dict[PacketKey, int]
    first_arrival_ns: dict[PacketKey, int]
    expected: set[Fault]
    after_close: int


@dataclass(frozen=True, slots=True)
class Detection:
    alerts: dict[Fault, int]
    flushed_at_close: set[Fault]


def stress_replay(recording: dict, scenario: str, seed: int) -> Replay:
    """Schedule transport faults before cutting observations at the receiver horizon."""
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown replay scenario: {scenario}")
    rng = Random(f"grace-window-v1:{seed}:{scenario}")
    samples = {(sample["channel"], sample["sequence"]): sample for sample in recording["samples"]}
    channels = sorted({channel for channel, _ in samples})
    internal = {
        channel: sorted(key for key in samples if key[0] == channel)[1:-1]
        for channel in channels
    }
    captures = {key: row["sample_time_ns"] for key, row in samples.items()}
    duration_ns = recording["duration_ns"]
    close_ns = duration_ns + FOLLOWUP_NS

    dropped: set[PacketKey] = set()
    if scenario in ("burst_loss", "mixed"):
        # Use distinct channels so the two bursts cannot overlap. Include a burst
        # near the end of capture to exercise timers still open at receiver close.
        early, tail = rng.sample(channels, 2)
        count = rng.randint(4, 8)
        start = rng.randrange(0, len(internal[early]) // 2)
        dropped.update(internal[early][start:start + count])
        dropped.update(internal[tail][-rng.randint(5, 9):])

    eligible = [key for channel in channels for key in internal[channel] if key not in dropped]
    extra_ms: dict[PacketKey, int] = {}
    if scenario in ("reordering", "mixed"):
        delayed = rng.sample(eligible, 8)
        reorder, in_order = delayed[:5], delayed[5:]
        extra_ms.update({key: rng.randint(85, 340) for key in reorder})
        extra_ms.update({key: rng.randint(50, 66) for key in in_order})
    if scenario in ("very_late", "mixed"):
        early = [key for key in eligible if captures[key] < duration_ns // 3 and key not in extra_ms]
        tail = [key for key in eligible if captures[key] > duration_ns * 3 // 4 and key not in extra_ms]
        medium, long, after_five_seconds = rng.sample(early, 3)
        extra_ms[medium] = rng.randint(390, 720)
        extra_ms[long] = rng.randint(1_180, 1_850)
        extra_ms[after_five_seconds] = rng.randint(5_260, 6_100)
        after_close = rng.choice(tail)
        extra_ms[after_close] = (close_ns - captures[after_close]) // MS + 250

    identical: set[PacketKey] = set()
    changed: set[PacketKey] = set()
    if scenario in ("changed_duplicates", "mixed"):
        copies = rng.sample([key for key in eligible if key not in extra_ms], 5)
        identical, changed = set(copies[:3]), set(copies[3:])

    skew = {}
    if scenario in ("clock_skew", "mixed"):
        # Offsets affect producer timestamps only. Delay truth uses the original
        # simulator clock. Include drift and both signs without a corrected clock.
        offsets = [-120, -85, 65, 90, 125]
        rng.shuffle(offsets)
        skew = {channel: (offset, rng.randint(-25, 25)) for channel, offset in zip(channels, offsets, strict=True)}

    expected = {
        Fault(kind, *key)
        for kind, keys in ((DROPOUT, dropped), (DUPLICATE, identical), (CONFLICT, changed))
        for key in keys
    }
    packets = []
    first_arrivals = {}
    for (channel, sequence), sample in samples.items():
        key = channel, sequence
        if key in dropped:
            continue
        capture_ns = captures[key]
        offset_ms, drift_ms = skew.get(channel, (0, 0))
        source_ns = capture_ns + offset_ms * MS + drift_ms * MS * capture_ns // duration_ns
        arrival = sample["arrival_time_ns"] + rng.randint(0, 25 * MS) + extra_ms.get(key, 0) * MS
        first_arrivals[key] = arrival
        if arrival - capture_ns > DELIVERY_BUDGET_NS:
            expected.add(Fault(LATE, *key))
        payload = tuple(sorted(sample["values"].items()))
        packets.append(ReplayPacket(channel, sequence, source_ns, arrival, payload))
        if key in changed:
            (name, value), *other = payload
            payload = ((name, value + 1.0), *other)
        if key in identical or key in changed:
            packets.append(ReplayPacket(channel, sequence, source_ns, arrival + rng.randint(10, 40) * MS, payload))

    observed = tuple(sorted(
        (packet for packet in packets if packet.arrival_time_ns <= close_ns),
        key=lambda packet: (packet.arrival_time_ns, packet.channel, packet.sequence),
    ))
    return Replay(observed, close_ns, captures, first_arrivals, expected, len(packets) - len(observed))


def timed_alerts(packets: tuple[ReplayPacket, ...], close_ns: int, grace_ms: int | None) -> Detection:
    """Issue alerts from received packets, with receiver-clock timers and a finite close.

    Zero grace gives an immediate baseline. None waits for receiver close before
    publishing all alerts. A receipt at exactly the deadline cancels its timer.
    Receipts at the close boundary are processed before any remaining gaps flush.
    """
    if grace_ms is not None and grace_ms < 0:
        raise ValueError("grace must be nonnegative")
    high_water: dict[str, int] = {}
    originals: dict[PacketKey, Payload] = {}
    pending: set[PacketKey] = set()
    timers: list[tuple[int, str, int]] = []
    alerts: dict[Fault, int] = {}

    def expire_before(now: int) -> None:
        while timers and timers[0][0] < now:
            deadline, channel, sequence = heappop(timers)
            if (channel, sequence) in pending:
                pending.remove((channel, sequence))
                alerts[Fault(DROPOUT, channel, sequence)] = deadline

    previous_arrival = -1
    for packet in packets:
        arrival = packet.arrival_time_ns
        if not previous_arrival <= arrival <= close_ns:
            raise ValueError("packets must be ordered by receiver time and lie within the replay")
        previous_arrival = arrival
        expire_before(arrival)
        channel, sequence = key = (packet.channel, packet.sequence)
        publish_ns = close_ns if grace_ms is None else arrival
        if key in originals:
            kind = DUPLICATE if packet.payload == originals[key] else CONFLICT
            alerts.setdefault(Fault(kind, *key), publish_ns)
            continue
        originals[key] = packet.payload
        pending.discard(key)
        if arrival - packet.source_time_ns > DELIVERY_BUDGET_NS:
            alerts[Fault(LATE, *key)] = publish_ns
        previous = high_water.get(channel, sequence)
        deadline = close_ns if grace_ms is None else arrival + grace_ms * MS
        for missing in range(previous + 1, sequence):
            pending.add((channel, missing))
            heappush(timers, (deadline, channel, missing))
        high_water[channel] = max(previous, sequence)

    expire_before(close_ns + 1)
    flushed = {Fault(DROPOUT, *key) for key in pending}
    alerts.update(dict.fromkeys(flushed, close_ns))
    return Detection(alerts, flushed)


@dataclass(slots=True)
class Scores:
    by_fault: dict[str, Counts] = field(default_factory=lambda: {kind: Counts() for kind in FAULT_KINDS})
    loss_delays_ns: list[int] = field(default_factory=list)
    flushed_true_losses: int = 0
    flushed_false_alerts: int = 0
    false_loss_received_by_close: int = 0
    false_loss_received_after_close: int = 0

    def update(self, replay: Replay, detection: Detection) -> None:
        actual = detection.alerts.keys()
        for kind, counts in self.by_fault.items():
            counts.update({alert for alert in actual if alert.kind == kind}, {fault for fault in replay.expected if fault.kind == kind})
        self.flushed_true_losses += len(detection.flushed_at_close & replay.expected)
        self.flushed_false_alerts += len(detection.flushed_at_close - replay.expected)
        for fault in actual - replay.expected:
            if fault.kind == DROPOUT:
                arrival = replay.first_arrival_ns[(fault.channel, fault.sequence)]
                if arrival <= replay.close_ns:
                    self.false_loss_received_by_close += 1
                else:
                    self.false_loss_received_after_close += 1
        for fault in replay.expected & actual:
            if fault.kind == DROPOUT:
                self.loss_delays_ns.append(detection.alerts[fault] - replay.capture_ns[(fault.channel, fault.sequence)])

    def as_dict(self) -> dict:
        delays = sorted(self.loss_delays_ns)
        percentile_ms = {
            f"p{percentile}": delays[(percentile * len(delays) + 99) // 100 - 1] / MS if delays else None
            for percentile in (50, 95)
        }
        return {
            "by_fault": {kind: counts.as_dict() for kind, counts in self.by_fault.items()},
            "capture_to_alert_ms": percentile_ms,
            "close_flush": {"true_losses": self.flushed_true_losses, "false_alerts": self.flushed_false_alerts},
            "false_loss_alerts": {
                "received_after_alert_by_close": self.false_loss_received_by_close,
                "arrival_scheduled_after_close": self.false_loss_received_after_close,
            },
        }


def run_sweep(first_seed: int, seed_count: int) -> dict:
    """Score each alert policy on the same observed stream and independent labels."""
    from robot_black_box.simulator import simulate

    windows = {"immediate_gap": 0, **{f"grace_{ms}_ms": ms for ms in GRACE_MS}, "replay_close": None}
    totals = {method: Scores() for method in windows}
    by_scenario = {scenario: {method: Scores() for method in windows} for scenario in SCENARIOS}
    late_beyond_close: Counter[str] = Counter()
    expected_counts: Counter[str] = Counter()
    for seed in range(first_seed, first_seed + seed_count):
        recording = simulate(f"grace-{seed}", seed)
        for scenario in SCENARIOS:
            replay = stress_replay(recording, scenario, seed)
            late_beyond_close[scenario] += replay.after_close
            expected_counts.update(fault.kind for fault in replay.expected)
            for method, grace_ms in windows.items():
                detection = timed_alerts(replay.packets, replay.close_ns, grace_ms)
                totals[method].update(replay, detection)
                by_scenario[scenario][method].update(replay, detection)
    return {
        "first_seed": first_seed,
        "seed_count": seed_count,
        "replays": seed_count * len(SCENARIOS),
        "receiver_followup_ms": FOLLOWUP_NS // MS,
        "delivery_budget_ms": DELIVERY_BUDGET_NS // MS,
        "expected_fault_counts": dict(expected_counts),
        "detectors": {method: {"grace_ms": windows[method], **scores.as_dict()} for method, scores in totals.items()},
        "scenarios": {
            scenario: {
                "packets_arriving_after_close": late_beyond_close[scenario],
                "detectors": {method: scores.as_dict() for method, scores in by_scenario[scenario].items()},
            }
            for scenario in SCENARIOS
        },
    }


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=54, help="first simulator seed")
    parser.add_argument("--seeds", type=int, default=12, help="number of consecutive simulator seeds")
    args = parser.parse_args()
    if not 1 <= args.seeds <= 64:
        parser.error("--seeds must be between 1 and 64")
    if not 0 <= args.seed <= 2**53 - args.seeds:
        parser.error("all simulator seeds must be between 0 and 2^53 - 1")
    print(json.dumps(run_sweep(args.seed, args.seeds), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
