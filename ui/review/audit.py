"""Audit trail: who did what, when. Append-only (enforced by database triggers)."""
from __future__ import annotations

from typing import Optional

from ui.db import repo


def log(action: str, actor: str, case_id: Optional[str] = None, **detail) -> None:
    repo.add_audit(case_id, actor or "unknown", action, detail)


def history(case_id: Optional[str] = None, limit: int = 500) -> list[dict]:
    return [{"time_utc": r.time_utc.isoformat(timespec="seconds"), "case_id": r.case_id, "actor": r.actor,
             "action": r.action, "detail": r.detail} for r in repo.list_audit(case_id, limit)]
