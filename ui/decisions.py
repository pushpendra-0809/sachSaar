"""Reviewer decisions, kept apart from flags.json. Append-only: a later line replaces an earlier one for the same flag.

A flag is identified by its case, rule and records, not by FLAG_001, because flag numbers can change between runs.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STORE = ROOT / "data" / "processed" / "decisions"
CHOICES = ("accepted", "rejected")


def flag_key(case_id: str, subtype: str, event_ids: list[str]) -> str:
    return "|".join([case_id, subtype, *sorted(event_ids)])


def _path(case_id: str, store: Path) -> Path:
    return store / f"{''.join(c if c.isalnum() or c in '-_' else '_' for c in case_id)}.jsonl"


def record(case_id: str, key: str, decision: str, reviewer: str, note: str, store: Path | None = None) -> dict:
    if decision not in CHOICES:
        raise ValueError(f"decision must be one of {CHOICES}")
    if decision == "rejected" and not note.strip():
        raise ValueError("a rejection needs a note saying why")
    if not reviewer.strip():
        raise ValueError("enter the reviewer's name first")
    store = store or STORE
    entry = {"flag_key": key, "decision": decision, "reviewer": reviewer.strip(), "note": note.strip(),
             "time_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    store.mkdir(parents=True, exist_ok=True)
    with _path(case_id, store).open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def latest(case_id: str, store: Path | None = None) -> dict[str, dict]:
    path = _path(case_id, store or STORE)
    if not path.exists():
        return {}
    out: dict[str, dict] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            entry = json.loads(line)
            out[entry["flag_key"]] = entry
    return out
