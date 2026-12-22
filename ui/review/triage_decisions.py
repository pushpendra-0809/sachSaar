"""Reviewer decisions about the triage queue. Append-only: what the system proposed is kept next to what the person chose."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from modules.triage.models import Priority, Recommendation
from ui.db import repo
from ui.db.models import TriageDecisionRow
from ui.review import audit
from ui.review.decisions import DecisionError

PENDING = "pending_review"
ALLOWED = {"accepted", "rejected", "changed", PENDING}  # back to pending: a decision can be reopened, never erased


@dataclass(frozen=True)
class ItemState:
    status: str = PENDING
    priority: Optional[str] = None  # set by a person; None means the system's own stands
    note: str = ""
    reviewer: str = ""
    history: list[TriageDecisionRow] = field(default_factory=list)


def states(case_id: str) -> dict[str, ItemState]:
    by_key: dict[str, list[TriageDecisionRow]] = {}
    for d in repo.list_triage_decisions(case_id):
        by_key.setdefault(d.item_key, []).append(d)
    return {k: ItemState(h[-1].new_status, h[-1].chosen_priority, h[-1].note, h[-1].reviewer, h) for k, h in by_key.items()}


def decide(case_id: str, item: Recommendation, title: str, ruleset: str, reviewer: str, new_status: str, note: str = "",
           priority: Optional[str] = None) -> TriageDecisionRow:
    reviewer, note = (reviewer or "").strip(), note.strip()
    now = states(case_id).get(item.key, ItemState())
    if new_status not in ALLOWED:
        raise DecisionError(f"Status must be one of {sorted(ALLOWED)}.")
    if not reviewer:
        raise DecisionError("Enter a reviewer name before deciding.")
    if new_status == "rejected" and not note:
        raise DecisionError("Give a short note saying why this does not need checking.")
    if new_status == "changed":
        if priority not in {p.value for p in Priority}:
            raise DecisionError("Choose P1, P2 or P3.")
        if priority == (now.priority or item.priority.value):
            raise DecisionError(f"It is already {priority}. Choose another priority.")
        if not note:
            raise DecisionError("Give a short note saying why the priority is changed.")
    chosen = priority if new_status == "changed" else None if new_status == PENDING else now.priority
    row = repo.add_triage_decision(TriageDecisionRow(
        case_id=case_id, item_key=item.key, title=title, reviewer=reviewer, previous_status=now.status, new_status=new_status,
        system_priority=item.priority.value, chosen_priority=chosen, ruleset=ruleset, note=note))
    audit.log("triage_decision", reviewer, case_id, item_key=item.key, title=title, previous_status=now.status, new_status=new_status,
              system_priority=item.priority.value, chosen_priority=chosen)
    return row
