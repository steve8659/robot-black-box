from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator

# Replay times and sequence numbers remain exact in the browser as well as in SQL.
MAX_SAFE_INTEGER = 2**53 - 1

RunId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")]
Channel = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_/-]{0,63}$")]
MetricName = Annotated[str, Field(pattern=r"^[^\x00]+$")]
RelativeNanoseconds = Annotated[int, Field(strict=True, ge=0, le=MAX_SAFE_INTEGER)]
SequenceNumber = Annotated[int, Field(strict=True, ge=0, le=MAX_SAFE_INTEGER)]
Seed = Annotated[int, Field(strict=True, ge=0, le=MAX_SAFE_INTEGER)]
SchemaVersion = Annotated[int, Field(strict=True, ge=1, le=1)]


class Sample(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel: Channel
    sequence: SequenceNumber
    sample_time_ns: RelativeNanoseconds
    arrival_time_ns: RelativeNanoseconds
    values: dict[MetricName, Annotated[FiniteFloat, Field(strict=True)]] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_arrival(self) -> Self:
        if self.arrival_time_ns < self.sample_time_ns:
            raise ValueError("arrival_time_ns must be at or after sample_time_ns")
        return self


class RecordingMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: SchemaVersion
    run_id: RunId
    scenario: str = Field(max_length=120, pattern=r"^[^\x00]+$")
    seed: Seed
    duration_ns: RelativeNanoseconds


class Recording(RecordingMetadata):
    samples: list[Sample]

    @model_validator(mode="after")
    def validate_samples(self) -> Self:
        sample_keys: set[tuple[str, int]] = set()
        for sample in self.samples:
            key = (sample.channel, sample.sequence)
            if key in sample_keys:
                raise ValueError("each (channel, sequence) pair must be unique")
            if sample.sample_time_ns > self.duration_ns:
                raise ValueError("sample_time_ns must be within the run duration")
            sample_keys.add(key)
        return self


class RunSummary(RecordingMetadata):
    sample_count: int
    channels: list[Channel]
