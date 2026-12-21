"""Derive telemetry facts and verify model-selected claims against their sources."""

from collections import defaultdict
from collections.abc import Iterable
from itertools import pairwise
from typing import Annotated, Literal, TypeGuard, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

from robot_black_box.models import RelativeNanoseconds, SequenceNumber
from projects.telemetry_validation.benchmark import DELIVERY_BUDGET_NS, DROPOUT, DUPLICATE, LATE, Packet


Channel = Literal["imu", "pose", "wheel_left", "wheel_right", "motor"]
FaultKind = Literal["sequence_dropout", "late_delivery", "duplicate_packet"]
SummaryStatus = Literal["incident", "no_fault_detected", "insufficient_evidence"]
CitationId = Annotated[str, Field(pattern=r"^R[1-9][0-9]*$", max_length=8)]
PositiveCount = Annotated[SequenceNumber, Field(ge=1)]
CHANNELS = frozenset(get_args(Channel))
MIN_SEQUENCES_FOR_CLEAR = 5
MIN_SPAN_FOR_CLEAR_NS = 400_000_000
MAX_READINGS = 20_000


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Reading(StrictModel):
    """One received reading, including the identity of a repeated delivery."""

    id: CitationId
    channel: Channel
    sequence: SequenceNumber
    sample_time_ns: RelativeNanoseconds
    arrival_time_ns: RelativeNanoseconds
    occurrence: PositiveCount

    @model_validator(mode="after")
    def validate_arrival(self) -> "Reading":
        if self.arrival_time_ns < self.sample_time_ns:
            raise ValueError("arrival time cannot precede capture time")
        return self


class Claim(StrictModel):
    """One supported fault finding with source timestamps in nanoseconds."""

    kind: FaultKind
    channel: Channel
    first_sequence: SequenceNumber
    last_sequence: SequenceNumber
    start_ns: RelativeNanoseconds
    end_ns: RelativeNanoseconds
    count: PositiveCount
    max_delay_ns: RelativeNanoseconds | None
    citation_ids: Annotated[tuple[CitationId, ...], Field(min_length=1, max_length=MAX_READINGS)]


class Evidence(StrictModel):
    status: SummaryStatus
    findings: tuple[Claim, ...]
    readings: tuple[Reading, ...]
    coverage: dict[Channel, SequenceNumber]


class Summary(StrictModel):
    status: SummaryStatus
    claims: tuple[Claim, ...]


def canonical_channel(channel: str) -> TypeGuard[Channel]:
    return channel in CHANNELS


def identify_readings(packets: Iterable[Packet]) -> tuple[Reading, ...]:
    """Map canonical numeric observations to run-local IDs in stable order."""
    accepted = []
    for index, packet in enumerate(packets):
        if index >= MAX_READINGS:
            raise ValueError(f"at most {MAX_READINGS} packets can be inspected per recording")
        if canonical_channel(packet.channel):
            accepted.append(packet)

    accepted.sort(key=lambda packet: (
        packet.channel, packet.sequence, packet.arrival_time_ns, packet.sample_time_ns,
    ))
    occurrences: defaultdict[tuple[str, int], int] = defaultdict(int)
    readings = []
    for index, packet in enumerate(accepted, start=1):
        key = (packet.channel, packet.sequence)
        occurrences[key] += 1
        readings.append(Reading(
            id=f"R{index}",
            channel=packet.channel,
            sequence=packet.sequence,
            sample_time_ns=packet.sample_time_ns,
            arrival_time_ns=packet.arrival_time_ns,
            occurrence=occurrences[key],
        ))
    return tuple(readings)


def _delivery_findings(deliveries: list[Reading]) -> list[Claim]:
    first = deliveries[0]
    delay = first.arrival_time_ns - first.sample_time_ns
    findings = []
    if delay > DELIVERY_BUDGET_NS:
        findings.append(Claim(
            kind=LATE, channel=first.channel, first_sequence=first.sequence, last_sequence=first.sequence,
            start_ns=first.sample_time_ns, end_ns=first.sample_time_ns, count=1, max_delay_ns=delay,
            citation_ids=(first.id,),
        ))
    if len(deliveries) > 1:
        findings.append(Claim(
            kind=DUPLICATE, channel=first.channel, first_sequence=first.sequence, last_sequence=first.sequence,
            start_ns=min(reading.sample_time_ns for reading in deliveries),
            end_ns=max(reading.sample_time_ns for reading in deliveries),
            count=len(deliveries) - 1, max_delay_ns=None,
            citation_ids=tuple(reading.id for reading in deliveries),
        ))
    return findings


def gather_evidence(packets: Iterable[Packet]) -> Evidence:
    """Generate facts from a closed capture, with no dependency on evaluator labels."""
    readings = identify_readings(packets)
    channels: dict[Channel, dict[int, list[Reading]]] = defaultdict(dict)
    for reading in readings:
        channels[reading.channel].setdefault(reading.sequence, []).append(reading)

    findings = []
    coverage = {}
    adequate_coverage = False
    for channel, sequences in channels.items():
        first_arrivals = [group[0] for group in sequences.values()]
        coverage[channel] = len(first_arrivals)
        if len(first_arrivals) >= MIN_SEQUENCES_FOR_CLEAR and all(
            left.sample_time_ns < right.sample_time_ns for left, right in pairwise(first_arrivals)
        ):
            adequate_coverage |= (
                first_arrivals[-1].sample_time_ns - first_arrivals[0].sample_time_ns >= MIN_SPAN_FOR_CLEAR_NS
            )
        for current, following in pairwise(first_arrivals):
            count = following.sequence - current.sequence - 1
            if count > 0 and current.sample_time_ns < following.sample_time_ns:
                findings.append(Claim(
                    kind=DROPOUT, channel=channel,
                    first_sequence=current.sequence + 1,
                    last_sequence=following.sequence - 1,
                    start_ns=current.sample_time_ns,
                    end_ns=following.sample_time_ns,
                    count=count, max_delay_ns=None,
                    citation_ids=(current.id, following.id),
                ))
        for group in sequences.values():
            findings.extend(_delivery_findings(group))

    cited_ids = {citation for claim in findings for citation in claim.citation_ids}
    if findings:
        status = "incident"
    elif adequate_coverage:
        status = "no_fault_detected"
    else:
        status = "insufficient_evidence"
    return Evidence(
        status=status,
        findings=tuple(findings),
        readings=tuple(reading for reading in readings if reading.id in cited_ids),
        coverage=coverage,
    )


def rule_summary(evidence: Evidence) -> Summary:
    return Summary(status=evidence.status, claims=evidence.findings)


def claim_supported(claim: Claim, evidence: Evidence) -> bool:
    """Both cited IDs and every factual field must agree with a derived finding."""
    reading_ids = {reading.id for reading in evidence.readings}
    return claim in evidence.findings and all(citation in reading_ids for citation in claim.citation_ids)


def validate_summary(candidate: Summary, evidence: Evidence) -> None:
    if candidate.status != evidence.status:
        raise ValueError("summary status does not match the evidence")
    claims = set(candidate.claims)
    if len(candidate.claims) != len(claims):
        raise ValueError("duplicate summary claims")
    reading_ids = {reading.id for reading in evidence.readings}
    if not claims.issubset(evidence.findings) or any(
        citation not in reading_ids for claim in claims for citation in claim.citation_ids
    ):
        raise ValueError("claim or citation does not match the evidence")
    if len(candidate.claims) != len(evidence.findings):
        raise ValueError("summary omitted supported findings")
