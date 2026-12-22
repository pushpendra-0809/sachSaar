"""SQLAlchemy models. Every table carries case_id so queries can be scoped to one case.

Events and flags are stored as validated JSON (the contract objects) plus the columns
needed to filter them. Decisions and the audit log are append-only: SQLite triggers
created in session.py refuse UPDATE and DELETE on them.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class CaseRow(Base):
    __tablename__ = "cases"

    case_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="open")
    processing_status: Mapped[str] = mapped_column(String(20), default="not_processed")
    synthetic: Mapped[bool] = mapped_column(default=False)
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_by: Mapped[str] = mapped_column(String(100), default="")


class EvidenceRow(Base):
    __tablename__ = "evidence"
    __table_args__ = (UniqueConstraint("case_id", "sha256", name="uq_evidence_case_hash"),)

    evidence_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.case_id"), index=True)
    original_filename: Mapped[str] = mapped_column(String(255))
    stored_path: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(Integer)
    detected_type: Mapped[str] = mapped_column(String(20))
    role: Mapped[str] = mapped_column(String(20), default="evidence")
    source_meta: Mapped[dict] = mapped_column(JSON, default=dict)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    uploaded_by: Mapped[str] = mapped_column(String(100), default="")
    provenance: Mapped[dict] = mapped_column(JSON, default=dict)


class EventRow(Base):
    __tablename__ = "events"

    pk: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.case_id"), index=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("processing_runs.run_id"), index=True)
    event_id: Mapped[str] = mapped_column(String(60))
    evidence_id: Mapped[str] = mapped_column(String(40))
    time_utc: Mapped[str | None] = mapped_column(String(40), nullable=True)
    source_kind: Mapped[str] = mapped_column(String(20))
    payload: Mapped[dict] = mapped_column(JSON)


class FlagRow(Base):
    __tablename__ = "flags"

    pk: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.case_id"), index=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("processing_runs.run_id"), index=True)
    flag_id: Mapped[str] = mapped_column(String(20))
    flag_key: Mapped[str] = mapped_column(String(64), index=True)
    type: Mapped[str] = mapped_column(String(40))
    band: Mapped[str] = mapped_column(String(10))
    payload: Mapped[dict] = mapped_column(JSON)


class DecisionRow(Base):
    __tablename__ = "decisions"

    decision_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.case_id"), index=True)
    flag_key: Mapped[str] = mapped_column(String(64), index=True)
    flag_id: Mapped[str] = mapped_column(String(20))
    reviewer: Mapped[str] = mapped_column(String(100))
    time_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    previous_status: Mapped[str] = mapped_column(String(20))
    new_status: Mapped[str] = mapped_column(String(20))
    note: Mapped[str] = mapped_column(Text, default="")
    edited_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class TriageDecisionRow(Base):
    """What a reviewer decided about one item of the triage queue. Append-only, like decisions."""
    __tablename__ = "triage_decisions"

    decision_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.case_id"), index=True)
    item_key: Mapped[str] = mapped_column(String(64), index=True)
    title: Mapped[str] = mapped_column(String(200))
    reviewer: Mapped[str] = mapped_column(String(100))
    time_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    previous_status: Mapped[str] = mapped_column(String(20))
    new_status: Mapped[str] = mapped_column(String(20))
    system_priority: Mapped[str] = mapped_column(String(2))  # what the system said at that moment
    chosen_priority: Mapped[str | None] = mapped_column(String(2), nullable=True)
    ruleset: Mapped[str] = mapped_column(String(40))
    note: Mapped[str] = mapped_column(Text, default="")


class AuditRow(Base):
    __tablename__ = "audit_log"

    audit_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_id: Mapped[str | None] = mapped_column(String(40), index=True, nullable=True)
    actor: Mapped[str] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(60))
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    time_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ProcessingRunRow(Base):
    __tablename__ = "processing_runs"

    run_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.case_id"), index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="running")
    extractor: Mapped[str] = mapped_column(String(20), default="regex")
    engine_info: Mapped[dict] = mapped_column(JSON, default=dict)
    log: Mapped[list] = mapped_column(JSON, default=list)
    failures: Mapped[list] = mapped_column(JSON, default=list)
    event_count: Mapped[int] = mapped_column(Integer, default=0)
    flag_count: Mapped[int] = mapped_column(Integer, default=0)


class CaseDeletionRow(Base):
    """Written before a case is deleted. Its presence is what lets the append-only triggers
    allow that one case's decision rows to be removed; the row itself stays as the record."""

    __tablename__ = "case_deletions"

    deletion_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_id: Mapped[str] = mapped_column(String(40), index=True)
    actor: Mapped[str] = mapped_column(String(100))
    reason: Mapped[str] = mapped_column(Text, default="")
    evidence_hashes: Mapped[list] = mapped_column(JSON, default=list)
    time_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
