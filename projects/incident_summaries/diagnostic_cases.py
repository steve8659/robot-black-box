"""Build a frozen, simulator-derived benchmark for cross-signal incident triage."""

from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import combinations, pairwise
from math import hypot
from random import Random
from statistics import median
from typing import Literal

from projects.telemetry_validation.benchmark import DELIVERY_BUDGET_NS, Packet


Split = Literal["dev", "heldout"]
ASSESSMENTS = (
    "low_drive_response", "traction_or_pose_disagreement", "asymmetric_drive_response",
    "transport_gap", "expected_stop", "normal_motion", "insufficient_evidence", "ambiguous_response",
)
FIELDS = {
    "motor": ("C", "left_command", "right_command"),
    "wheel_left": ("L", "speed_rad_s"),
    "wheel_right": ("R", "speed_rad_s"),
    "pose": ("P", "x_m", "y_m"),
    "imu": ("I", "angular_velocity_z_rad_s"),
}
FACT_COLUMNS = ("id", "signal", "state", "value", "unit", "source_ids")
SAMPLE_COLUMNS = ("id", "channel", "sequence", "sample_ms", "arrival_ms", "values")
MOTION_GROUP = ("C", "L", "R", "P")
FAMILIES = (
    "normal_motion", "expected_stop", "low_drive_response", "traction_or_pose_disagreement",
    "asymmetric_drive_response", "transport_gap", "insufficient_evidence", "ambiguous_response",
)
# The split and seed ranges are fixed before model evaluation. The second and
# fourth held-out variants add decoy transport faults and noisier observations.
SCHEDULE = {
    "dev": tuple((family, variant) for variant in range(2) for family in FAMILIES
                 if variant == 0 or family in FAMILIES[2:6]),
    "heldout": tuple((family, variant + 2) for variant in range(4) for family in FAMILIES),
}


@dataclass(frozen=True, slots=True)
class ObservedSample:
    id: str
    channel: str
    sequence: int
    sample_ms: int
    arrival_ms: int
    values: tuple[float, ...]

    def row(self) -> tuple:
        return self.id, self.channel, self.sequence, self.sample_ms, self.arrival_ms, self.values


@dataclass(frozen=True, slots=True)
class ObservedFact:
    id: str
    signal: str
    state: str
    value: str
    unit: str
    source_ids: tuple[str, ...]

    def row(self) -> tuple:
        return self.id, self.signal, self.state, self.value, self.unit, self.source_ids


@dataclass(frozen=True, slots=True)
class DiagnosticTruth:
    assessment: str
    support_any: tuple[tuple[str, ...], ...]
    injected_mechanism: str


@dataclass(frozen=True, slots=True)
class DiagnosticCase:
    case_id: str
    split: Split
    family: str
    packets: tuple[Packet, ...]
    signals: tuple[ObservedSample, ...]
    evidence: tuple[ObservedFact, ...]
    window_ms: tuple[int, int]
    expected: DiagnosticTruth

    def prompt_evidence(self) -> dict:
        """Expose observed facts without the split, scenario generator or answer."""
        return {"window_ms": self.window_ms, "columns": FACT_COLUMNS,
                "facts": [fact.row() for fact in self.evidence]}

    def raw_prompt(self) -> dict:
        return {"window_ms": self.window_ms, "columns": SAMPLE_COLUMNS,
                "channel_values": {channel: names[1:] for channel, names in FIELDS.items()},
                "readings": [sample.row() for sample in self.signals]}


def _sources(samples: Sequence[ObservedSample]) -> tuple[str, ...]:
    if not samples:
        return ()
    return tuple(dict.fromkeys((samples[0].id, samples[-1].id)))


def _band(value: float, low: float, high: float, low_state: str, high_state: str) -> str:
    if value <= low:
        return low_state
    if value >= high:
        return high_state
    return "mixed"


def _movement_fact(channel: str, readings: Sequence[ObservedSample]) -> ObservedFact:
    code = FIELDS[channel][0]
    if len(readings) < 4:
        units = {"motor": "rad/s", "pose": "m/s"}
        return ObservedFact(code, channel, "unavailable", str(len(readings)),
                            f"samples; need 4 for {units.get(channel, 'rad/s')}", _sources(readings))
    if channel == "motor":
        medians = [median(abs(row.values[index]) for row in readings) for index in range(2)]
        state = _band(max(medians), 0.8, 3.0, "idle", "mixed")
        if min(medians) >= 3.0:
            state = "active"
        return ObservedFact(code, channel, state, ",".join(f"{n:.2f}" for n in medians),
                            "rad/s", _sources(readings))
    if channel == "pose":
        pairs = [(left, right) for left, right in pairwise(readings) if right.sequence == left.sequence + 1]
        if len(pairs) < 3:
            return ObservedFact(code, channel, "unavailable", str(len(pairs)),
                                "adjacent pairs; need 3", _sources(readings))
        value = median(
            hypot(right.values[0] - left.values[0], right.values[1] - left.values[1])
            * 1000 / (right.sample_ms - left.sample_ms)
            for left, right in pairs
        )
        state = _band(value, 0.11, 0.23, "stationary", "moving")
        return ObservedFact(code, channel, state, f"{value:.2f}", "m/s",
                            tuple(dict.fromkeys(item.id for pair in pairs for item in pair)))
    value = median(row.values[0] for row in readings)
    if channel == "imu":
        state = _band(abs(value), 0.10, 0.20, "straight", "turning")
    else:
        state = _band(abs(value), 1.6, 2.8, "slow", "moving")
    return ObservedFact(code, channel, state, f"{value:+.2f}", "rad/s", _sources(readings))


def derive_facts(signals: Sequence[ObservedSample]) -> tuple[ObservedFact, ...]:
    """Aggregate aligned noisy samples without access to injected event labels."""
    by_channel: dict[str, list[ObservedSample]] = defaultdict(list)
    for sample in sorted(signals, key=lambda row: (row.channel, row.sequence, row.arrival_ms)):
        by_channel[sample.channel].append(sample)
    fact_rows = []
    missing = late = repeats = 0
    transport_sources = []
    for channel in FIELDS:
        seen: dict[int, ObservedSample] = {}
        for sample in by_channel[channel]:
            first = seen.setdefault(sample.sequence, sample)
            if first is not sample:
                repeats += 1
                transport_sources.extend((first.id, sample.id))
        readings = list(seen.values())
        for current, following in pairwise(readings):
            gap = following.sequence - current.sequence - 1
            if gap:
                missing += gap
                transport_sources.extend((current.id, following.id))
        for sample in readings:
            if sample.arrival_ms - sample.sample_ms > DELIVERY_BUDGET_NS // 1_000_000:
                late += 1
                transport_sources.append(sample.id)
        fact_rows.append(_movement_fact(channel, readings))
    state = "internal_gap" if missing else "late_or_repeated" if late or repeats else "no_internal_gap"
    fact_rows.append(ObservedFact("T", "transport", state, f"{missing},{late},{repeats}",
                                  "gaps,late,repeat", tuple(dict.fromkeys(transport_sources))))
    return tuple(fact_rows)


def _acceptable(required: tuple[str, ...], optional: tuple[str, ...] = ()) -> tuple[tuple[str, ...], ...]:
    return tuple(required + group for size in range(len(optional) + 1) for group in combinations(optional, size))


def _truth(family: str, variant: int) -> DiagnosticTruth:
    """Record the intervention and the observable conclusion as separate fields."""
    values = {
        "normal_motion": (_acceptable(MOTION_GROUP, ("I", "T")), "unmodified drive signals with sensor noise"),
        "expected_stop": (_acceptable(("C", "P"), ("L", "R", "I")), "simulator reached the planned stop"),
        "low_drive_response": (_acceptable(MOTION_GROUP, ("I", "T")), "scaled encoder and position displacement"),
        "traction_or_pose_disagreement": (_acceptable(MOTION_GROUP, ("I", "T")), "scaled pose displacement only"),
        "asymmetric_drive_response": (_acceptable(("C", "L", "R"), ("P", "I", "T")), "scaled one encoder only"),
        "transport_gap": (_acceptable(("C", "P", "T"), ("L", "R", "I")), "suppressed interior IMU packets"),
        "ambiguous_response": (_acceptable(MOTION_GROUP, ("I", "T")), "scaled both encoders without changing pose"),
    }
    if family == "insufficient_evidence":
        missing = "P" if variant % 2 else "C"
        supports = _acceptable((missing,), tuple(code for code in MOTION_GROUP if code != missing))
        return DiagnosticTruth(family, supports, f"retained only two readings for {missing}")
    support_any, mechanism = values[family]
    return DiagnosticTruth(family, support_any, mechanism)


def _scale(family: str, variant: int, rng: Random) -> dict[str, float]:
    response = rng.uniform(0.06, 0.20)
    if family == "low_drive_response":
        return {"wheel_left": response, "wheel_right": response, "pose": response, "imu": response}
    if family == "traction_or_pose_disagreement":
        return {"pose": response}
    if family == "asymmetric_drive_response":
        return {"wheel_left" if variant % 2 else "wheel_right": response}
    if family == "ambiguous_response":
        return {"wheel_left": response, "wheel_right": response}
    return {}


def _window(family: str, variant: int, rng: Random) -> tuple[int, int]:
    if family == "expected_stop":
        return 112, 119
    # Include straight and legitimately asymmetric turning commands without
    # drawing across a command transition inside an aggregate window.
    begin, end = ((13, 30), (47, 68), (87, 100))[variant % 3]
    start = rng.randint(begin, end - 8)
    return start, start + 8


def _observations(recording: dict, family: str, variant: int, seed: int) -> tuple:
    rng = Random(f"robot-diagnosis-v1:{seed}")
    start, end = _window(family, variant, rng)
    scale = _scale(family, variant, rng)
    pos_origin = next(row["values"] for row in recording["samples"]
                      if row["channel"] == "pose" and row["sequence"] == start)
    records_by_code = defaultdict(int)
    rows = []
    packets = []
    noisy = variant in {1, 3, 5}
    gap_start = start + rng.randint(2, 3)
    gap_size = rng.randint(2, 3)
    for packet in recording["samples"]:
        channel, sequence = packet["channel"], packet["sequence"]
        if not start <= sequence <= end:
            continue
        if family == "transport_gap" and channel == "imu" and gap_start <= sequence < gap_start + gap_size:
            continue
        if noisy and channel == "imu" and sequence == start + 6 and family not in {"transport_gap", "expected_stop"}:
            continue
        if family == "insufficient_evidence" and channel == ("pose" if variant % 2 else "motor"):
            if sequence >= start + 2:
                continue
        sample_ms = packet["sample_time_ns"] // 1_000_000
        lag_ms = rng.randint(8, 31)
        if noisy and sequence == start + 1 and channel == "wheel_left":
            lag_ms += rng.randint(70, 130)
        sample_values = []
        code, *fields = FIELDS[channel]
        for name in fields:
            value = packet["values"][name]
            factor = scale.get(channel, 1)
            if channel == "pose":
                value = pos_origin[name] + (value - pos_origin[name]) * factor
                value += rng.gauss(0, 0.0012 if noisy else 0.00045)
            else:
                value *= factor
                if channel != "motor":
                    value += rng.gauss(0, 0.13 if noisy else 0.04)
            if noisy and channel == "wheel_right" and sequence == start + 4:
                value += rng.choice((-1, 1)) * rng.uniform(1.8, 2.4)
            sample_values.append(round(value, 4))
        arrival_times = [sample_ms + lag_ms]
        if noisy and channel == "wheel_right" and sequence == start + 1:
            arrival_times.append(sample_ms + lag_ms + 16)
        for arrival_ms in arrival_times:
            records_by_code[code] += 1
            rows.append(ObservedSample(f"{code}{records_by_code[code]}", channel, sequence,
                                       sample_ms, arrival_ms, tuple(sample_values)))
            packets.append(Packet(channel, sequence, sample_ms * 1_000_000, arrival_ms * 1_000_000))
    return tuple(rows), tuple(packets), (start * 100, end * 100)


def iter_cases(split: Split | None = None) -> Iterator[DiagnosticCase]:
    """Generate 44 cases over disjoint development and held-out seed ranges."""
    from robot_black_box.simulator import simulate

    if split is not None and split not in SCHEDULE:
        raise ValueError(f"unknown diagnostic split: {split}")
    selected = SCHEDULE if split is None else {split: SCHEDULE[split]}
    for name, plan in selected.items():
        seed_start = 8200 if name == "heldout" else 120
        for index, (family, variant) in enumerate(plan, start=1):
            seed = seed_start + index
            capture = simulate("diagnostic-capture", seed)
            readings, packets, window = _observations(capture, family, variant, seed)
            yield DiagnosticCase(f"{name}-{index:02d}", name, family, packets, readings,
                                 derive_facts(readings), window, _truth(family, variant))
