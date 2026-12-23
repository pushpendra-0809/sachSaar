"""Data contracts shared by every module.

The brief's agreed fields are all here. Fields added beyond the brief are listed in
docs/contracts.md. Pydantic rejects any record that does not fit: an event with no
usable source pointer cannot exist.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

SourceKind = Literal[
    "chat", "sms", "email", "audio", "call_log", "file_meta",
    "pdf", "docx", "xml", "sql", "sqlite", "zip", "log", "text", "json",
]
TimeStatus = Literal["exact", "missing", "ambiguous", "assumed_zone"]
ClaimKind = Literal["location", "amount_sent", "upi_id", "otp_shared", "asleep_or_away", "call_time"]

FlagType = Literal[
    "time_conflict",
    "missing_timestamp",
    "claim_vs_evidence",
    "metadata_mismatch",
    "possible_duplicate",
    "fraud_pattern",
]
FlagSubtype = Literal[
    "claim_vs_evidence_location",
    "amount_mismatch",
    "identifier_mismatch",
    "otp_then_debit",
    "missing_timestamp",
    "possible_duplicate",
    "sender_header_mismatch",
    "claim_vs_activity",
    "time_conflict",
    "metadata_mismatch",
    "cdr_imei_change",
    "cdr_imsi_change",
    "cdr_overlapping_calls",
    "cdr_impossible_travel",
    "cdr_duplicate_record",
]
SUBTYPE_TO_TYPE: dict[str, str] = {
    "claim_vs_evidence_location": "claim_vs_evidence",
    "amount_mismatch": "claim_vs_evidence",
    "identifier_mismatch": "claim_vs_evidence",
    "claim_vs_activity": "claim_vs_evidence",
    "otp_then_debit": "fraud_pattern",
    "missing_timestamp": "missing_timestamp",
    "possible_duplicate": "possible_duplicate",
    "sender_header_mismatch": "metadata_mismatch",
    "metadata_mismatch": "metadata_mismatch",
    "time_conflict": "time_conflict",
    "cdr_imei_change": "metadata_mismatch",
    "cdr_imsi_change": "metadata_mismatch",
    "cdr_overlapping_calls": "time_conflict",
    "cdr_impossible_travel": "time_conflict",
    "cdr_duplicate_record": "possible_duplicate",
}
# Plain names shown in the interface and the PDF.
FINDING_NAMES = {
    "claim_vs_evidence_location": "Location conflict",
    "amount_mismatch": "Amount mismatch",
    "identifier_mismatch": "UPI ID mismatch",
    "otp_then_debit": "OTP shared, then a debit",
    "missing_timestamp": "Missing timestamp",
    "possible_duplicate": "Possible duplicate SMS",
    "sender_header_mismatch": "Unknown bank sender ID",
    "claim_vs_activity": "Statement against activity",
    "time_conflict": "Call time conflict",
    "metadata_mismatch": "File date conflict",
    "cdr_imei_change": "Device IMEI changed",
    "cdr_imsi_change": "SIM IMSI changed",
    "cdr_overlapping_calls": "Overlapping voice calls",
    "cdr_impossible_travel": "Impossible cell-tower travel",
    "cdr_duplicate_record": "Duplicate CDR entry",
}
FlagStatus = Literal["open", "accepted", "rejected", "edited"]


class SourceRef(BaseModel):
    evidence_id: str
    file: str
    line: Optional[int] = Field(default=None, ge=1)
    row: Optional[int] = Field(default=None, ge=1)
    audio_start: Optional[float] = Field(default=None, ge=0)
    audio_end: Optional[float] = Field(default=None, ge=0)
    segment: Optional[str] = None
    transcript_id: Optional[str] = None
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
        if self.line is not None and self.segment:
            return f"{self.file} {self.segment} (line {self.line})"
        if self.line is not None:
            return f"{self.file} line {self.line}"
        if self.row is not None and self.segment:
            return f"{self.file} {self.segment} (row {self.row})"
        if self.row is not None:
            return f"{self.file} row {self.row}"
        if self.audio_start is not None:
            return f"{self.file} {self.audio_start:.1f}s to {self.audio_end:.1f}s"
        return f"{self.file} {self.segment}"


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
    def _engine_word(cls, v):
        """modules/timeline calls an unconfirmed zone "assumed"; these screens call it "assumed_zone"."""
        return "assumed_zone" if v == "assumed" else v

    @model_validator(mode="after")
    def _time_consistent(self) -> "Event":
        if self.time_status == "missing" and self.time_utc is not None:
            raise ValueError("time_status 'missing' but time_utc is set")
        if self.time_utc is None and self.time_status != "missing":
            self.time_status = "missing"
        if self.time_utc is None:
            self.needs_review = True
        return self


class FlagReason(BaseModel):
    stated: str
    observed: str
    inferred: str
    unverified: str

    def as_text(self) -> str:
        return " ".join(p for p in (self.stated, self.observed, self.inferred) if p)


class Confidence(BaseModel):
    band: Literal["high", "medium", "low"]
    rule: Literal["deterministic", "heuristic"]
    completeness: Literal["complete", "partial"]
    model: Literal["none", "asr_uncertain", "llm_extracted", "reference_transcript"]
    review: Literal["unverified", "accepted", "rejected", "edited"] = "unverified"
    basis: list[str] = Field(default_factory=list)


class Flag(BaseModel):
    flag_id: str
    flag_key: str
    case_id: str
    type: FlagType
    subtype: FlagSubtype
    event_ids: list[str] = Field(min_length=1)
    evidence_ids: list[str] = Field(default_factory=list)
    transcript_ids: list[str] = Field(default_factory=list)
    reason: FlagReason
    confidence: Confidence
    rule_id: str
    rule_params: dict = Field(default_factory=dict)
    needs_review: bool = False
    status: FlagStatus = "open"
    reviewer_note: Optional[str] = None

    @model_validator(mode="after")
    def _type_matches_subtype(self) -> "Flag":
        if SUBTYPE_TO_TYPE[self.subtype] != self.type:
            raise ValueError(f"subtype {self.subtype} belongs to type {SUBTYPE_TO_TYPE[self.subtype]}")
        return self


class Decision(BaseModel):
    decision_id: int
    case_id: str
    flag_key: str
    flag_id: str
    reviewer: str
    time_utc: str
    previous_status: FlagStatus
    new_status: FlagStatus
    note: str = ""
    edited_reason: Optional[str] = None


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
    kind: SourceKind
    timezone: str = "Asia/Kolkata"
    timezone_confirmed: bool = True
    date_order: Literal["DMY", "MDY"] = "DMY"
    recording_start: Optional[str] = None
    device: str = ""
    speakers: list[str] = Field(default_factory=list)
