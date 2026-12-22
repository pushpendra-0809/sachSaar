"""What a flag looks like. A flag says that records disagree. It never says who is right, or that anyone lied."""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, model_validator

from modules.timeline.models import Event
from modules.timeline.time_normalizer import instant

FlagType = Literal["time_conflict", "missing_timestamp", "claim_vs_evidence", "metadata_mismatch",
                   "possible_duplicate", "pattern", "llm_contradiction"]
STATUS = "open, not reviewed"


class Record(BaseModel):
    """One side of a flag: the value, and exactly where it is written."""
    what: str
    value: str
    event_id: Optional[str] = None  # None only for a value that comes from the case notes
    evidence_id: Optional[str] = None
    transcript_id: Optional[str] = None
    file: str
    line: Optional[int] = None
    row: Optional[int] = None
    audio_start: Optional[float] = None
    audio_end: Optional[float] = None
    segment: Optional[str] = None
    source_text: str = ""
    time_ist: Optional[str] = None
    time_utc: Optional[str] = None
    original_time: str = ""
    time_status: Optional[str] = None


class TimeGap(BaseModel):
    seconds: int
    text: str


class ScoreStep(BaseModel):
    why: str
    points: float


class Flag(BaseModel):
    flag_id: str
    case_id: str
    type: FlagType
    subtype: str
    reason: str
    not_shown: str  # what these records do not establish
    record_a: Record
    record_b: Optional[Record] = None  # None when the flag is about one record, such as a missing time
    event_ids: list[str] = Field(min_length=1)
    evidence_ids: list[str] = Field(default_factory=list)
    transcript_ids: list[str] = Field(default_factory=list)
    time_gap: Optional[TimeGap] = None  # None when there is one record, or one of them has no time
    confidence: float = Field(ge=0, le=1)
    confidence_steps: list[ScoreStep]
    detected_by: Literal["rule", "LLM"]
    rule_id: Optional[str] = None
    rule_settings: dict = Field(default_factory=dict)
    status: Literal["open, not reviewed"] = STATUS

    @model_validator(mode="after")
    def _steps_add_up(self) -> "Flag":
        if abs(sum(s.points for s in self.confidence_steps) - self.confidence) > 1e-6:
            raise ValueError("the confidence steps do not add up to the confidence")
        records = [r for r in (self.record_a, self.record_b) if r is not None]
        if not self.evidence_ids:
            seen_ev: list[str] = []
            for r in records:
                if r.evidence_id and r.evidence_id not in seen_ev:
                    seen_ev.append(r.evidence_id)
            self.evidence_ids = seen_ev
        if not self.transcript_ids:
            seen_tr: list[str] = []
            for r in records:
                if r.transcript_id and r.transcript_id not in seen_tr:
                    seen_tr.append(r.transcript_id)
            self.transcript_ids = seen_tr
        return self


def record(e: Event, what: str, value: str) -> Record:
    s = e.source
    return Record(what=what, value=value, event_id=e.event_id,
                  evidence_id=s.evidence_id, transcript_id=s.transcript_id,
                  file=s.file, line=s.line, row=s.row,
                  audio_start=s.audio_start, audio_end=s.audio_end, segment=s.segment, source_text=e.text,
                  time_ist=e.time_ist, time_utc=e.time_utc, original_time=e.raw_time, time_status=e.time_status)


def gap_between(a: Event, b: Event) -> Optional[TimeGap]:
    if not a.time_utc or not b.time_utc:
        return None
    seconds = int(abs((instant(a.time_utc) - instant(b.time_utc)).total_seconds()))
    return TimeGap(seconds=seconds, text=span(seconds))


def span(seconds: int) -> str:
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    parts = [f"{n} {unit}" for n, unit in ((days, "d"), (hours, "h"), (minutes, "min"), (secs, "s")) if n]
    return " ".join(parts) or "0 s"
