"""Typed records used inside the engine. An event that does not say where it came from cannot exist."""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

SourceKind = Literal[
    "chat", "sms", "email", "audio", "call_log", "file_meta",
    "image", "video", "pdf", "docx", "xml", "sql", "sqlite", "zip", "log", "text", "json", "unknown",
]
TimeStatus = Literal["exact", "missing", "ambiguous", "assumed"]
ClaimKind = Literal["location", "amount_sent", "upi_id", "otp_shared", "asleep_or_away", "call_time"]


class SourceRef(BaseModel):
    evidence_id: str
    file: str
    line: Optional[int] = Field(default=None, ge=1)
    row: Optional[int] = Field(default=None, ge=1)
    audio_start: Optional[float] = Field(default=None, ge=0)
    audio_end: Optional[float] = Field(default=None, ge=0)
    segment: Optional[str] = None  # a transcript segment name, for events that arrive without a line or row
    transcript_id: Optional[str] = None  # optional for non-audio evidence; never fabricated
    char_span: Optional[tuple[int, int]] = None

    @model_validator(mode="after")
    def _must_point_somewhere(self) -> "SourceRef":
        if self.line is None and self.row is None and self.audio_start is None and not self.segment:
            raise ValueError("source pointer needs a line, a row, an audio start or a segment")
        if self.audio_start is not None:
            if self.audio_end is None or self.audio_end < self.audio_start:
                raise ValueError("audio_end must be set and not before audio_start")
        return self

    def label(self) -> str:
        if self.line is not None:
            return f"{self.file} line {self.line}"
        if self.row is not None:
            return f"{self.file} row {self.row}"
        if self.audio_start is not None:
            return f"{self.file} {self.audio_start:.1f}s to {self.audio_end:.1f}s"
        return f"{self.file} segment {self.segment}"


class Claim(BaseModel):
    kind: ClaimKind
    value: str
    quote: str
    explicit: bool = True
    spoken: bool = False  # read aloud: words converted to symbols or digits, as heard
    extractor: Literal["regex", "llm"] = "regex"
    cached: bool = False


class AsrSignals(BaseModel):
    engine: str
    model: str
    transcript_kind: Literal["asr", "reference_transcript"]
    avg_logprob: Optional[float] = None
    no_speech_prob: Optional[float] = None
    compression_ratio: Optional[float] = None
    uncertain: bool = False
    uncertain_reason: str = ""


class Event(BaseModel):
    event_id: str
    case_id: str
    time_utc: Optional[str] = None
    time_ist: Optional[str] = None
    time_status: TimeStatus = "exact"
    raw_time: str = ""
    source: SourceRef
    source_kind: SourceKind
    type: str
    sender: str = ""
    text: str
    language: str = "unknown"
    is_forwarded: bool = False
    amount: Optional[float] = None
    place: Optional[str] = None
    vpa: Optional[str] = None
    meta: dict = Field(default_factory=dict)
    claims: list[Claim] = Field(default_factory=list)
    asr: Optional[AsrSignals] = None
    confidence: Optional[str] = None
    needs_review: bool = False

    @field_validator("time_status", mode="before")
    @classmethod
    def _app_spelling(cls, v):
        return "assumed" if v == "assumed_zone" else v  # the SachSaar app's word for it

    @model_validator(mode="after")
    def _time_consistent(self) -> "Event":
        if self.time_status == "missing" and self.time_utc is not None:
            raise ValueError("time_status 'missing' but time_utc is set")
        if self.time_utc is None and self.time_status != "missing":
            self.time_status = "missing"
        if self.time_utc is None:
            self.needs_review = True
        return self


class TranscriptSegment(BaseModel):
    index: int = Field(ge=1)
    start: float = Field(ge=0)
    end: float = Field(ge=0)
    text: str
    speaker: Optional[str] = None
    avg_logprob: Optional[float] = None
    no_speech_prob: Optional[float] = None
    compression_ratio: Optional[float] = None


class Transcript(BaseModel):
    audio_file: str
    audio_sha256: str
    kind: Literal["asr", "reference_transcript"]
    engine: str
    model: str
    language_detected: Optional[str] = None
    seconds_taken: Optional[float] = None
    audio_seconds: Optional[float] = None
    cached: bool = False
    segments: list[TranscriptSegment]


class CaseSettings(BaseModel):
    account_holder: str = ""
    account_last4: str = ""
    home_city: str = ""
    known_bank_sender_headers: list[str] = Field(default_factory=list)
    bank_keywords: list[str] = Field(default_factory=lambda: ["bank", "a/c", "kyc"])
    contacts: dict[str, str] = Field(default_factory=dict)


class SourceMeta(BaseModel):
    """How to read one file. timezone_confirmed is False when the zone is only the configured default."""
    kind: SourceKind
    timezone: str = "Asia/Kolkata"
    timezone_confirmed: bool = False
    date_order: Literal["DMY", "MDY"] = "DMY"
    recording_start: Optional[str] = None
