"""The audit log in readable form. The stored log is untouched; the full detail stays in its own column."""
from __future__ import annotations

from datetime import datetime

import pandas as pd

import json

from ui.screens.components import esc, when

ACTIONS = {
    "case_created": "Created the case", "case_settings_changed": "Changed case details",
    "case_status_changed": "Changed case status", "case_deleted": "Deleted the case",
    "upload_rejected": "Refused a file", "upload_failed": "Could not store a file",
    "evidence_uploaded": "Stored evidence", "case_notes_applied": "Applied case notes",
    "source_meta_changed": "Changed source details", "integrity_check": "Checked all hashes",
    "processing_started": "Started processing", "processing_finished": "Finished processing",
    "processing_failed": "Processing failed", "flag_decision": "Decided a finding", "triage_decision": "Decided a triage item", "report_exported": "Exported a report",
}


def summary(action: str, d: dict) -> str:
    if action == "flag_decision":
        return f"{d.get('flag_id')}: {d.get('previous_status')} to {d.get('new_status')}"
    if action == "triage_decision":
        return f"{d.get('title')}: {d.get('previous_status')} to {d.get('new_status')}" + (f", {d['chosen_priority']}" if d.get("chosen_priority") else "")
    if action == "processing_finished":
        return f"{d.get('events')} events, {d.get('flags')} findings, {d.get('failures')} failures"
    if action == "evidence_uploaded":
        return f"{d.get('filename')} as {d.get('evidence_id')}"
    if action == "integrity_check":
        return f"{d.get('files')} files, " + ("all match" if d.get("all_intact") else "MISMATCH FOUND")
    return ", ".join(f"{k.replace('_', ' ')}: {v}" for k, v in d.items() if not isinstance(v, (dict, list)))


def activity_frame(rows: list[dict], full: bool = False) -> pd.DataFrame:
    return pd.DataFrame([{
        "Time": when(datetime.fromisoformat(r["time_utc"])), "Case": r["case_id"] or "", "By": r["actor"],
        "Action": ACTIONS.get(r["action"], r["action"]), "Summary": summary(r["action"], r["detail"] or {}),
        **({"Recorded detail": r["detail"]} if full else {}),
    } for r in rows])


def activity_markup(rows: list[dict], full: bool = False) -> str:
    """The audit log as a feed. Every value is escaped; full=True adds the recorded detail exactly as stored."""
    out = []
    for r in rows:
        detail = r["detail"] or {}
        extra = (f"<code>{esc(json.dumps(detail, ensure_ascii=False))}</code>" if full and detail else "")
        out.append(f"<div class='ss-act-row'><time>{esc(when(datetime.fromisoformat(r['time_utc'])))}</time>"
                   f"<span class='case'>{esc(r['case_id'] or 'all')}</span>"
                   f"<span class='what'><b>{esc(ACTIONS.get(r['action'], r['action']))}</b> {esc(summary(r['action'], detail))}{extra}</span>"
                   f"<span class='by'>{esc(r['actor'])}</span></div>")
    return f"<div class='ss-act{' tall' if full else ''}' tabindex='0'>" + "".join(out) + "</div>" if out else ""
