"""What Observer, Driver and the review page exchange. Strict: an unknown field, or a finding without a source, is refused."""
from __future__ import annotations

from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = "1.0"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Domain(str, Enum):
    FORENSIC = "forensic"  # about the evidence: times, sources, records that disagree
    INCIDENT = "incident"  # about a possible security incident: codes, accounts, look-alike senders


class Priority(str, Enum):
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"


class Category(str, Enum):
    CONTRADICTION = "contradiction"
    TIMELINE_ANOMALY = "timeline_anomaly"
    DUPLICATE = "duplicate"
    EVIDENCE_GAP = "evidence_gap"
    INTEGRITY_WARNING = "integrity_warning"
    INCIDENT_INDICATOR = "incident_indicator"


CheckType = Literal["verify_timestamp", "verify_source", "check_corroboration"]


# ---- what goes in: a read-only copy of the case, made by adapter.py

class SourceFile(Strict):
    evidence_id: str = Field(min_length=1)
    file: str = Field(min_length=1)
    sha256: Optional[str] = None
    intact: Optional[bool] = None  # None: not checked in this run
    problem: Optional[str] = None  # why nothing, or not everything, could be read from it


class CaseEvent(Strict):
    event_id: str = Field(min_length=1)
    evidence_id: str = Field(min_length=1)
    pointer: dict[str, Any] = Field(min_length=1)  # file, and line, row, seconds or segment, exactly as the pipeline wrote it
    transcript_id: Optional[str] = None
    kind: str = ""
    sender: str = ""
    text: str = ""
    time_utc: Optional[str] = None
    time_status: str = "exact"
    amount: Optional[float] = None
    upi_ids: tuple[str, ...] = ()
    unsure_speech: bool = False


class CaseFlag(Strict):
    flag_id: str
    rule: str  # the flag's subtype in modules/flags: location, amount, upi_id ...
    reason: str
    not_shown: str = ""
    event_ids: tuple[str, ...] = Field(min_length=1)
    support: int = Field(ge=0, le=100)  # the flag's own score out of 100: from a fixed table, not a probability
    read_aloud: bool = False


class CaseContext(Strict):
    case_id: str = Field(min_length=1)
    files: tuple[SourceFile, ...] = ()
    events: tuple[CaseEvent, ...] = ()
    flags: tuple[CaseFlag, ...] = ()


# ---- what comes out

class EvidenceRef(Strict):
    evidence_id: str = Field(min_length=1)
    event_id: Optional[str] = None  # None when the finding is about the whole file
    transcript_id: Optional[str] = None
    source_pointer: dict[str, Any] = Field(min_length=1)
    sha256: Optional[str] = None


class Recheck(Strict):
    """The one extra look the Driver may ask the Observer for."""
    check: CheckType
    asked_because: str
    outcome: str
    new_evidence: tuple[str, ...] = ()  # events found by it


class Observation(Strict):
    observation_id: str
    key: str  # stays the same when the case is processed again, so reviewer decisions are kept
    rule: str
    origin: Literal["existing_flag", "rule", "llm_observer"]
    flag_id: Optional[str] = None
    domains: tuple[Domain, ...] = Field(min_length=1)
    category: Category
    title: str
    description: str
    impact: int = Field(ge=0, le=100)
    impact_why: str
    urgency: int = Field(ge=0, le=100)
    evidence_strength: int = Field(ge=0, le=100)
    evidence_refs: tuple[EvidenceRef, ...] = Field(min_length=1)
    limitations: tuple[str, ...] = ()
    recheck: Optional[Recheck] = None
    requires_review: Literal[True] = True


class RecheckRequest(Strict):
    observation_id: str
    check: CheckType
    reason: str


class ScoreLine(Strict):
    factor: Literal["impact", "urgency", "evidence_strength", "corroboration", "dependency"]
    value: int = Field(ge=0, le=100)
    weight: float = Field(ge=0, le=1)
    points: float
    why: str


class Recommendation(Strict):
    recommendation_id: str
    observation_id: str
    key: str
    priority: Priority
    priority_score: float = Field(ge=0, le=100)
    raised: bool = False  # lifted to P1 because impact and urgency are both very high
    urgency_override_reason: Optional[str] = None
    certainty_disclaimer: str = (
        "Priority indicates review order only and does not imply factual certainty, "
        "guilt, or confirmed malicious activity."
    )
    score: tuple[ScoreLine, ...] = Field(min_length=5, max_length=5)
    reason: str
    recommended_action: str
    check_together: tuple[str, ...] = ()  # other observations about the same records
    evidence_refs: tuple[EvidenceRef, ...] = Field(min_length=1)
    llm_explanation: Optional[dict[str, Any]] = None
    status: Literal["pending_review"] = "pending_review"  # decisions are kept by the app, never written here
    requires_human_approval: Literal[True] = True


class TriageResult(Strict):
    schema_version: Literal["1.0"] = SCHEMA_VERSION
    run_id: str = ""
    case_id: str
    ruleset: str
    execution_mode: Literal["rule_only", "hybrid"] = "rule_only"
    llm_provider: Optional[str] = None
    llm_model: Optional[str] = None
    llm_calls_used: int = Field(default=0, ge=0)
    llm_calls_limit: int = Field(default=4, ge=0)
    llm_fallback_used: bool = False
    input_artifact_hashes: dict[str, str] = Field(default_factory=dict)
    unavailable_metadata: tuple[str, ...] = ()
    llm_notes: tuple[str, ...] = ()
    observations: tuple[Observation, ...]
    recommendations: tuple[Recommendation, ...]  # most pressing first
    rechecks: int = Field(ge=0)
    warnings: tuple[str, ...] = ()
