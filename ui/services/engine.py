"""The screens' link to the timeline and flag engine in modules/flags. No rule lives here.

The engine finds the flags. This file only rewrites each one in the shape the screens were built for: the four-part
reason, a confidence band and the stable flag key that reviewer decisions are stored under. Event IDs are passed
through unchanged, so every flag still points at the app's own records.
"""
from __future__ import annotations

import hashlib

from modules.flags import run_events
from ui.contracts.schemas import CaseSettings, Confidence, Event, Flag, FlagReason

SUBTYPE = {"location": "claim_vs_evidence_location", "amount": "amount_mismatch", "upi_id": "identifier_mismatch",
           "otp_then_debit": "otp_then_debit", "missing_timestamp": "missing_timestamp",
           "repeated_sms": "possible_duplicate", "sender_id": "sender_header_mismatch",
           "asleep_but_active": "claim_vs_activity", "call_time": "time_conflict", "file_dates": "metadata_mismatch",
           "cdr_imei_change": "cdr_imei_change", "cdr_imsi_change": "cdr_imsi_change",
           "cdr_overlapping_calls": "cdr_overlapping_calls", "cdr_impossible_travel": "cdr_impossible_travel",
           "cdr_duplicate_record": "cdr_duplicate_record"}
TYPE = {"pattern": "fraud_pattern"}
HIGH, MEDIUM = 0.85, 0.65  # bands over the engine's points score: 0.90 exact rules are high, 0.70 linked rules medium


def band(score: float) -> str:
    return "high" if score >= HIGH else "medium" if score >= MEDIUM else "low"


def _where(r) -> str:
    if r.line:
        return f"line {r.line}"
    if r.row:
        return f"row {r.row}"
    if r.audio_start is not None:
        return f"{r.audio_start:.1f} s to {(r.audio_end or r.audio_start):.1f} s"
    return r.segment or ""


def _says(r) -> str:
    text = f"{r.file} {_where(r)}: {r.what} {r.value}".strip()
    return text + (f' ("{r.source_text}")' if r.source_text else "") + "."


def convert(case_id: str, f) -> Flag:
    subtype = SUBTYPE[f.subtype]
    steps = [s.why for s in f.confidence_steps]
    times = [r.time_status for r in (f.record_a, f.record_b) if r is not None]
    conf = Confidence(
        band=band(f.confidence),
        rule="deterministic" if f.detected_by == "rule" else "heuristic",
        completeness="complete" if all(t == "exact" for t in times) else "partial",
        model="asr_uncertain" if any("speech recognition" in w for w in steps)
        else "llm_extracted" if f.detected_by == "LLM" or any("language model" in w for w in steps) else "none",
        basis=[f"{s.why} ({s.points:+.2f})" for s in f.confidence_steps] + [f"score {f.confidence:.2f}, not a probability"])
    key = hashlib.sha256(f"{case_id}|{subtype}|{'|'.join(sorted(f.event_ids))}".encode()).hexdigest()[:16]
    return Flag(flag_id=f.flag_id, flag_key=key, case_id=case_id, type=TYPE.get(f.type, f.type), subtype=subtype,
                event_ids=f.event_ids,
                evidence_ids=list(getattr(f, "evidence_ids", [])),
                transcript_ids=list(getattr(f, "transcript_ids", [])),
                confidence=conf, rule_id=f.rule_id or "", rule_params=f.rule_settings,
                needs_review=conf.band == "low",
                reason=FlagReason(stated=_says(f.record_a),
                                  observed=_says(f.record_b) if f.record_b else "No second record: see the reason.",
                                  inferred=f.reason, unverified=f.not_shown))


def run_rules(case_id: str, events: list[Event], notes: CaseSettings) -> list[Flag]:
    """The engine's flags for these events. A check that could not finish stops processing, so a list is never silently short."""
    result = run_events([e.model_dump(mode="json") for e in events], notes.model_dump(mode="json"))
    broken = [p for p in result.problems if p.get("file") == "(rules)" or "record" in p]
    if broken:
        raise RuntimeError("; ".join(str(p.get("error")) for p in broken))
    return [convert(case_id, f) for f in result.flags if f.subtype in SUBTYPE]
