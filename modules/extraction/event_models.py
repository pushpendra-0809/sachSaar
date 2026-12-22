
# event_models.py

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class SourcePointer(BaseModel):
    """Traceability to the original synthetic evidence."""

    model_config = ConfigDict(extra="forbid")

    evidence_id: str = Field(min_length=1)
    transcript_id: str | None = Field(default=None, min_length=1)
    segment_id: str | None = Field(default=None, min_length=1)

    # Exact supporting text
    quote: str = Field(min_length=1)

    # Optional timestamp from audio transcription
    start_time: float | None = Field(default=None, ge=0)
    end_time: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def validate_time_range(self) -> "SourcePointer":
        if (
            self.start_time is not None
            and self.end_time is not None
            and self.end_time < self.start_time
        ):
            raise ValueError("end_time must be greater than or equal to start_time")
        return self


class ExtractedEvent(BaseModel):
    """A single structured event."""

    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(min_length=1)

    # Event details
    event_type: str = Field(min_length=1)
    description: str = Field(min_length=1)

    # People/entities involved
    actors: list[str] = Field(default_factory=list)
    location: str | None = None

    # Temporal information
    event_date: datetime | None = None
    date_precision: Literal[
        "exact",
        "approximate",
        "relative",
        "unknown"
    ] = "unknown"

    # Extraction metadata
    confidence: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)

    # Source traceability
    source: SourcePointer

    # Human review status
    review_status: Literal[
        "pending",
        "approved",
        "rejected",
        "edited"
    ] = "pending"


class EventsDocument(BaseModel):
    """Root contract for events.json."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0"
    events: list[ExtractedEvent]
