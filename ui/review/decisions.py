"""Reviewer decisions. Append-only: the original AI flag is never changed.

A flag's current status is the new_status of its latest decision, or "open" if it has none.
Decisions are tied to the flag's stable key (rule + events), so they carry over when a case
is re-processed and the same flag is raised again.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from ui.contracts.schemas import Decision, Flag
from ui.db import repo
from ui.db.models import DecisionRow
from ui.review import audit

ALLOWED = {"accepted", "rejected", "edited"}


class DecisionError(ValueError):
    pass


@dataclass(frozen=True)
class ReviewState:
    status: str
    note: Optional[str]
    edited_reason: Optional[str]
    reviewer: Optional[str]
    decided_at: Optional[str]
    history: list[Decision]


def _to_contract(r: DecisionRow) -> Decision:
    return Decision(decision_id=r.decision_id, case_id=r.case_id, flag_key=r.flag_key, flag_id=r.flag_id,
                    reviewer=r.reviewer, time_utc=r.time_utc.isoformat(timespec="seconds"),
                    previous_status=r.previous_status, new_status=r.new_status, note=r.note or "",
                    edited_reason=r.edited_reason)


def decisions_for_case(case_id: str) -> list[Decision]:
    return [_to_contract(r) for r in repo.list_decisions(case_id)]


def review_states(case_id: str, flags: list[Flag]) -> dict[str, ReviewState]:
    by_key: dict[str, list[Decision]] = {}
    for d in decisions_for_case(case_id):
        by_key.setdefault(d.flag_key, []).append(d)
    out = {}
    for f in flags:
        hist = by_key.get(f.flag_key, [])
        last = hist[-1] if hist else None
        edited = next((d.edited_reason for d in reversed(hist) if d.edited_reason), None)
        out[f.flag_key] = ReviewState(status=last.new_status if last else "open",
                                      note=last.note if last else None, edited_reason=edited,
                                      reviewer=last.reviewer if last else None,
                                      decided_at=last.time_utc if last else None, history=hist)
    return out


def decide(case_id: str, flag: Flag, reviewer: str, new_status: str, note: str = "",
           edited_reason: Optional[str] = None) -> Decision:
    if flag.case_id != case_id:
        raise DecisionError("This flag belongs to a different case.")
    if new_status not in ALLOWED:
        raise DecisionError(f"Status must be one of {sorted(ALLOWED)}.")
    reviewer = (reviewer or "").strip()
    if not reviewer:
        raise DecisionError("Enter a reviewer name before deciding.")
    if new_status == "edited" and not (edited_reason or "").strip():
        raise DecisionError("An edit needs the corrected finding text.")
    if new_status == "rejected" and not note.strip():
        raise DecisionError("Give a short note saying why the flag is rejected.")
    previous = review_states(case_id, [flag])[flag.flag_key].status
    row = repo.add_decision(DecisionRow(case_id=case_id, flag_key=flag.flag_key, flag_id=flag.flag_id,
                                        reviewer=reviewer, previous_status=previous, new_status=new_status,
                                        note=note.strip(), edited_reason=(edited_reason or "").strip() or None))
    audit.log("flag_decision", reviewer, case_id, flag_id=flag.flag_id, flag_key=flag.flag_key,
              previous_status=previous, new_status=new_status)
    return _to_contract(row)
