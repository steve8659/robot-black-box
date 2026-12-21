"""Generate the preregistered planar differential-drive diagnosis challenge."""

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import combinations
import json
from math import cos, exp, sin
from pathlib import Path
from random import Random

from projects.telemetry_validation.benchmark import Packet

from .diagnostic_cases import ASSESSMENTS, DiagnosticCase, DiagnosticTruth, FIELDS, ObservedSample, derive_facts


PROTOCOL_PATH = Path(__file__).with_name("fresh_trial") / "protocol.json"
MOTION_IDS = ("C", "L", "R", "P")


@dataclass(frozen=True, slots=True)
class RunSettings:
    times_ms: tuple[int, ...]
    wheel_radius_m: float
    axle_m: float
    response_s: float
    velocity_rad_s: float
    turn_bias: float
    wheel_gain: tuple[float, float]
    traction: float
    encoder_gain: float
    encoder_noise: float
    position_noise_m: float
    missing_channel: str | None
    missing_indexes: tuple[int, ...]


def _setup(family: str, rng: Random) -> RunSettings:
    period = rng.randint(50, 150)
    start = rng.randint(100, 3500)
    count = rng.randint(11, 20)
    times = tuple(start + i * period + rng.randint(-8, 8) for i in range(count))
    radius = rng.uniform(0.06, 0.13)
    axle = rng.uniform(0.28, 0.47)
    lag = rng.uniform(0.05, 0.18)
    target = rng.uniform(2.3, 9.0) * rng.choice((-1, 1))
    # The weakened side is measured against a comparable command. Healthy and
    # other fault families also cover commands for substantially curved paths.
    turn = rng.uniform(-0.14, 0.14) if family == "asymmetric_drive_response" else rng.uniform(-0.38, 0.38)
    gains = (rng.uniform(0.91, 1.04), rng.uniform(0.91, 1.04))
    traction = encoder_gain = 1.0
    missing_channel = None
    missing = ()
    if family == "expected_stop":
        target = 0.0
    elif family == "low_drive_response":
        gains = (rng.uniform(0.14, 0.44), rng.uniform(0.14, 0.44))
    elif family == "asymmetric_drive_response":
        gains = (rng.uniform(0.10, 0.45), rng.uniform(0.89, 1.02))
        if rng.getrandbits(1):
            gains = gains[::-1]
    elif family == "traction_or_pose_disagreement":
        traction = rng.uniform(0.09, 0.42)
    elif family == "ambiguous_response":
        encoder_gain = rng.uniform(0.10, 0.35)
    elif family == "insufficient_evidence":
        missing_channel = rng.choice(("motor", "wheel_left", "wheel_right", "pose"))
        retained = set(rng.sample(range(count), rng.randint(0, 3)))
        missing = tuple(i for i in range(count) if i not in retained)
    elif family == "transport_gap":
        missing_channel = rng.choice(tuple(FIELDS))
        length = rng.randint(2, min(count - 6, 7))
        first = rng.randint(1, count - length - 1)
        missing = tuple(range(first, first + length))
    return RunSettings(times, radius, axle, lag, target, turn, gains, traction, encoder_gain,
                       rng.uniform(0.05, 0.42), rng.uniform(0.0006, 0.008), missing_channel, missing)


def _expected(family: str, settings: RunSettings) -> DiagnosticTruth:
    # These labels describe the interventions and unavailable measurements.
    # They are chosen without consulting telemetry feature bands or rule output.
    requirements = {
        "normal_motion": (MOTION_IDS, ("I", "T"), "calibrated rolling response"),
        "expected_stop": (("C", "P"), ("L", "R", "I", "T"), "commanded stop"),
        "low_drive_response": (MOTION_IDS, ("I", "T"), "reduced gains on both motors"),
        "asymmetric_drive_response": (("C", "L", "R"), ("P", "I", "T"), "reduced gain on one motor"),
        "traction_or_pose_disagreement": (MOTION_IDS, ("I", "T"), "travel reduced relative to wheel rotation"),
        "ambiguous_response": (MOTION_IDS, ("I", "T"), "wheel measurement attenuation with unchanged motion"),
        "transport_gap": (("C", "P", "T"), ("L", "R", "I"), "interior run of dropped packets"),
    }
    if family == "insufficient_evidence":
        assert settings.missing_channel is not None
        missing_id = FIELDS[settings.missing_channel][0]
        required = (missing_id,)
        optional = tuple(code for code in MOTION_IDS if code != missing_id)
        mechanism = f"stopped reporting {settings.missing_channel} for most of the window"
    else:
        required, optional, mechanism = requirements[family]
    support = tuple(required + subset for count in range(len(optional) + 1)
                    for subset in combinations(optional, count))
    return DiagnosticTruth(family, support, mechanism)


def _signals(settings: RunSettings, rng: Random) -> tuple[tuple[ObservedSample, ...], tuple[Packet, ...]]:
    x, y = rng.uniform(-2, 2), rng.uniform(-2, 2)
    heading = rng.uniform(-3.14, 3.14)
    phase = rng.uniform(0, 6.28)
    start = settings.times_ms[0]
    previous_ms = start - 100
    left = settings.velocity_rad_s * settings.wheel_gain[0] * (1 - settings.turn_bias)
    right = settings.velocity_rad_s * settings.wheel_gain[1] * (1 + settings.turn_bias)
    first_sequence = rng.randint(10, 900)
    decoy_channel = rng.choice(tuple(FIELDS))
    decoy_index = rng.randint(2, len(settings.times_ms) - 3)
    decoy = rng.choice(("none", "drop", "late", "repeat"))
    seen: dict[str, int] = defaultdict(int)
    samples = []
    packets = []
    for index, sample_ms in enumerate(settings.times_ms):
        step = (sample_ms - previous_ms) / 1000
        previous_ms = sample_ms
        velocity = settings.velocity_rad_s * (1 + 0.13 * sin((sample_ms - start) / 300 + phase))
        left_command = velocity * (1 - settings.turn_bias)
        right_command = velocity * (1 + settings.turn_bias)
        alpha = 1 - exp(-step / settings.response_s)
        left += alpha * (left_command * settings.wheel_gain[0] - left)
        right += alpha * (right_command * settings.wheel_gain[1] - right)
        speed = settings.wheel_radius_m * (left + right) * 0.5 * settings.traction
        yaw = settings.wheel_radius_m * (right - left) / settings.axle_m * settings.traction
        x += speed * cos(heading + 0.5 * yaw * step) * step
        y += speed * sin(heading + 0.5 * yaw * step) * step
        heading += yaw * step
        readings = {
            "motor": (left_command, right_command),
            "wheel_left": (left * settings.encoder_gain + rng.gauss(0, settings.encoder_noise),),
            "wheel_right": (right * settings.encoder_gain + rng.gauss(0, settings.encoder_noise),),
            "pose": (x + rng.gauss(0, settings.position_noise_m), y + rng.gauss(0, settings.position_noise_m)),
            "imu": (yaw + rng.gauss(0, 0.045),),
        }
        for channel, values in readings.items():
            if channel == settings.missing_channel and index in settings.missing_indexes:
                continue
            packet_decoy = decoy if channel == decoy_channel and index == decoy_index else "none"
            if packet_decoy == "drop" and channel != settings.missing_channel:
                continue
            arrival_ms = sample_ms + rng.randint(4, 39)
            if packet_decoy == "late":
                arrival_ms += rng.randint(55, 180)
            deliveries = (arrival_ms, arrival_ms + rng.randint(1, 25)) if packet_decoy == "repeat" else (arrival_ms,)
            sequence = first_sequence + index
            code = FIELDS[channel][0]
            rounded = tuple(round(value, 6) for value in values)
            for delivery_ms in deliveries:
                seen[code] += 1
                samples.append(ObservedSample(f"{code}{seen[code]}", channel, sequence, sample_ms, delivery_ms, rounded))
                packets.append(Packet(channel, sequence, sample_ms * 1_000_000, delivery_ms * 1_000_000))
    return tuple(samples), tuple(packets)


def iter_fresh_cases() -> Iterator[DiagnosticCase]:
    """Draw the complete fixed-seed challenge, without filtering by any score."""
    protocol = json.loads(PROTOCOL_PATH.read_text(encoding="utf-8"))
    rng = Random(protocol["generator_seed"])
    families = list(ASSESSMENTS) * protocol["cases_per_assessment"]
    rng.shuffle(families)
    for index, family in enumerate(families, start=1):
        run_rng = Random(rng.getrandbits(64))
        settings = _setup(family, run_rng)
        expected = _expected(family, settings)
        samples, packets = _signals(settings, run_rng)
        window = settings.times_ms[0], settings.times_ms[-1]
        yield DiagnosticCase(f"fresh-{index:02d}", "heldout", family, packets, samples,
                             derive_facts(samples), window, expected)
