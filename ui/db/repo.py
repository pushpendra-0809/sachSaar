"""All database reads and writes. Every function that touches case data takes case_id
and filters on it, so one case can never read another case's rows by accident."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import delete, func, select

from ui.contracts.schemas import Event, Flag
from ui.db.models import (
    AuditRow,
    CaseDeletionRow,
    CaseRow,
    DecisionRow,
    EventRow,
    EvidenceRow,
    FlagRow,
    ProcessingRunRow,
    TriageDecisionRow,
)
from ui.db.session import session_scope


class NotFound(LookupError):
    pass


# ------------------------------------------------------------------ cases
def next_case_id() -> str:
    with session_scope() as s:
        ids = s.scalars(select(CaseRow.case_id)).all()
        deleted = s.scalars(select(CaseDeletionRow.case_id)).all()
    used = {int(i.split("_")[1]) for i in [*ids, *deleted] if i.startswith("CASE_") and i.split("_")[1].isdigit()}
    return f"CASE_{(max(used) + 1 if used else 1):03d}"


def create_case(title: str, description: str, created_by: str, synthetic: bool, settings: dict,
                case_id: Optional[str] = None) -> CaseRow:
    with session_scope() as s:
        row = CaseRow(case_id=case_id or next_case_id(), title=title, description=description,
                      created_by=created_by, synthetic=synthetic, settings=settings)
        s.add(row)
    return row


def get_case(case_id: str) -> CaseRow:
    with session_scope() as s:
        row = s.get(CaseRow, case_id)
        if row is None:
            raise NotFound(f"case {case_id} not found")
        return row


def list_cases(include_archived: bool = True) -> list[CaseRow]:
    with session_scope() as s:
        q = select(CaseRow).order_by(CaseRow.created_at)
        if not include_archived:
            q = q.where(CaseRow.status != "archived")
        return list(s.scalars(q).all())


def update_case(case_id: str, **fields) -> CaseRow:
    allowed = {"title", "description", "status", "processing_status", "settings"}
    with session_scope() as s:
        row = s.get(CaseRow, case_id)
        if row is None:
            raise NotFound(f"case {case_id} not found")
        for key, value in fields.items():
            if key not in allowed:
                raise ValueError(f"field {key} cannot be changed")
            setattr(row, key, value)
        return row


def record_case_deletion(case_id: str, actor: str, reason: str, evidence_hashes: list[str]) -> None:
    with session_scope() as s:
        s.add(CaseDeletionRow(case_id=case_id, actor=actor, reason=reason, evidence_hashes=evidence_hashes))


def purge_case_rows(case_id: str) -> None:
    """Remove a case's data rows. Only works after record_case_deletion (decision trigger)."""
    with session_scope() as s:
        s.execute(delete(DecisionRow).where(DecisionRow.case_id == case_id))
        s.execute(delete(TriageDecisionRow).where(TriageDecisionRow.case_id == case_id))
        s.execute(delete(FlagRow).where(FlagRow.case_id == case_id))
        s.execute(delete(EventRow).where(EventRow.case_id == case_id))
        s.execute(delete(ProcessingRunRow).where(ProcessingRunRow.case_id == case_id))
        s.execute(delete(EvidenceRow).where(EvidenceRow.case_id == case_id))
        s.execute(delete(CaseRow).where(CaseRow.case_id == case_id))


# ------------------------------------------------------------------ evidence
def next_evidence_id(case_id: str) -> str:
    with session_scope() as s:
        n = s.scalar(select(func.count()).select_from(EvidenceRow).where(EvidenceRow.case_id == case_id)) or 0
    return f"EVD_{case_id.split('_', 1)[-1]}_{n + 1:02d}"


def find_evidence_by_hash(case_id: str, sha256: str) -> Optional[EvidenceRow]:
    with session_scope() as s:
        return s.scalar(select(EvidenceRow).where(EvidenceRow.case_id == case_id, EvidenceRow.sha256 == sha256))


def add_evidence(row: EvidenceRow) -> EvidenceRow:
    with session_scope() as s:
        s.add(row)
    return row


def list_evidence(case_id: str, role: Optional[str] = None) -> list[EvidenceRow]:
    with session_scope() as s:
        q = select(EvidenceRow).where(EvidenceRow.case_id == case_id).order_by(EvidenceRow.evidence_id)
        if role:
            q = q.where(EvidenceRow.role == role)
        return list(s.scalars(q).all())


def get_evidence(case_id: str, evidence_id: str) -> EvidenceRow:
    with session_scope() as s:
        row = s.scalar(select(EvidenceRow).where(EvidenceRow.case_id == case_id,
                                                 EvidenceRow.evidence_id == evidence_id))
        if row is None:
            raise NotFound(f"evidence {evidence_id} not found in {case_id}")
        return row


def update_evidence_meta(case_id: str, evidence_id: str, source_meta: dict) -> None:
    with session_scope() as s:
        row = s.scalar(select(EvidenceRow).where(EvidenceRow.case_id == case_id,
                                                 EvidenceRow.evidence_id == evidence_id))
        if row is None:
            raise NotFound(f"evidence {evidence_id} not found in {case_id}")
        row.source_meta = source_meta


# ------------------------------------------------------------------ processing runs
def start_run(case_id: str, extractor: str) -> int:
    with session_scope() as s:
        row = ProcessingRunRow(case_id=case_id, extractor=extractor)
        s.add(row)
        s.flush()
        return row.run_id


def finish_run(case_id: str, run_id: int, status: str, log: list[str], failures: list[dict],
               engine_info: dict, events: list[Event], flags: list[Flag]) -> None:
    with session_scope() as s:
        run = s.get(ProcessingRunRow, run_id)
        if run is None or run.case_id != case_id:
            raise NotFound(f"run {run_id} not found in {case_id}")
        for e in events:
            s.add(EventRow(case_id=case_id, run_id=run_id, event_id=e.event_id,
                           evidence_id=e.source.evidence_id, time_utc=e.time_utc,
                           source_kind=e.source_kind, payload=e.model_dump(mode="json")))
        for f in flags:
            s.add(FlagRow(case_id=case_id, run_id=run_id, flag_id=f.flag_id, flag_key=f.flag_key,
                          type=f.type, band=f.confidence.band, payload=f.model_dump(mode="json")))
        run.status = status
        run.log = log
        run.failures = failures
        run.engine_info = engine_info
        run.event_count = len(events)
        run.flag_count = len(flags)
        run.finished_at = datetime.now(timezone.utc)


def latest_run(case_id: str, successful_only: bool = True) -> Optional[ProcessingRunRow]:
    with session_scope() as s:
        q = select(ProcessingRunRow).where(ProcessingRunRow.case_id == case_id)
        if successful_only:
            q = q.where(ProcessingRunRow.status.in_(["ok", "partial"]))
        return s.scalar(q.order_by(ProcessingRunRow.run_id.desc()).limit(1))


def list_runs(case_id: str) -> list[ProcessingRunRow]:
    with session_scope() as s:
        return list(s.scalars(select(ProcessingRunRow).where(ProcessingRunRow.case_id == case_id)
                              .order_by(ProcessingRunRow.run_id.desc())).all())


def load_events(case_id: str, run_id: Optional[int] = None) -> list[Event]:
    run_id = run_id or _latest_run_id(case_id)
    if run_id is None:
        return []
    with session_scope() as s:
        rows = s.scalars(select(EventRow).where(EventRow.case_id == case_id, EventRow.run_id == run_id)
                         .order_by(EventRow.pk)).all()
        return [Event.model_validate(r.payload) for r in rows]


def load_flags(case_id: str, run_id: Optional[int] = None) -> list[Flag]:
    run_id = run_id or _latest_run_id(case_id)
    if run_id is None:
        return []
    with session_scope() as s:
        rows = s.scalars(select(FlagRow).where(FlagRow.case_id == case_id, FlagRow.run_id == run_id)
                         .order_by(FlagRow.pk)).all()
        return [Flag.model_validate(r.payload) for r in rows]


def _latest_run_id(case_id: str) -> Optional[int]:
    run = latest_run(case_id)
    return run.run_id if run else None


# ------------------------------------------------------------------ decisions
def add_decision(row: DecisionRow) -> DecisionRow:
    with session_scope() as s:
        s.add(row)
        s.flush()
        return row


def list_decisions(case_id: str) -> list[DecisionRow]:
    with session_scope() as s:
        return list(s.scalars(select(DecisionRow).where(DecisionRow.case_id == case_id)
                              .order_by(DecisionRow.decision_id)).all())


def add_triage_decision(row: TriageDecisionRow) -> TriageDecisionRow:
    with session_scope() as s:
        s.add(row)
        s.flush()
        return row


def list_triage_decisions(case_id: str) -> list[TriageDecisionRow]:
    with session_scope() as s:
        return list(s.scalars(select(TriageDecisionRow).where(TriageDecisionRow.case_id == case_id)
                              .order_by(TriageDecisionRow.decision_id)).all())


# ------------------------------------------------------------------ audit
def add_audit(case_id: Optional[str], actor: str, action: str, detail: dict) -> None:
    with session_scope() as s:
        s.add(AuditRow(case_id=case_id, actor=actor, action=action, detail=detail))


def list_audit(case_id: Optional[str] = None, limit: int = 500) -> list[AuditRow]:
    with session_scope() as s:
        q = select(AuditRow).order_by(AuditRow.audit_id.desc()).limit(limit)
        if case_id is not None:
            q = q.where(AuditRow.case_id == case_id)
        return list(s.scalars(q).all())


# ------------------------------------------------------------------ dashboard
def dashboard_counts(only: Optional[set[str]] = None) -> dict:
    """Totals over every case, or over the case IDs in `only`."""
    with session_scope() as s:
        cases = s.scalar(select(func.count()).select_from(CaseRow)) or 0
        active = s.scalar(select(func.count()).select_from(CaseRow).where(CaseRow.status != "archived")) or 0
        evidence = s.scalar(select(func.count()).select_from(EvidenceRow).where(EvidenceRow.role == "evidence")) or 0
        failures = 0
        events = 0
        flag_keys: list[tuple[str, str]] = []
        for (case_id,) in s.execute(select(CaseRow.case_id)).all():
            if only is not None and case_id not in only:
                continue
            run = s.scalar(select(ProcessingRunRow).where(ProcessingRunRow.case_id == case_id,
                                                          ProcessingRunRow.status.in_(["ok", "partial"]))
                           .order_by(ProcessingRunRow.run_id.desc()).limit(1))
            last_any = s.scalar(select(ProcessingRunRow).where(ProcessingRunRow.case_id == case_id)
                                .order_by(ProcessingRunRow.run_id.desc()).limit(1))
            if last_any is not None:
                failures += len(last_any.failures or [])
                if last_any.status == "failed":
                    failures += 1
            if run is None:
                continue
            events += run.event_count
            flag_keys += [(case_id, k) for k in s.scalars(select(FlagRow.flag_key)
                                                          .where(FlagRow.run_id == run.run_id)).all()]
        reviewed_keys = {(d.case_id, d.flag_key) for d in s.scalars(select(DecisionRow)).all()}
    reviewed = sum(1 for k in flag_keys if k in reviewed_keys)
    return {"cases": cases, "active_cases": active, "evidence_files": evidence, "events": events,
            "flags": len(flag_keys), "reviewed_flags": reviewed, "open_flags": len(flag_keys) - reviewed,
            "processing_failures": failures}
