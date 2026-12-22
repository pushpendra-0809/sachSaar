"""Multi-model extraction orchestration, pointer filtering, and cross-checking.

Produces the existing ``EventsDocument`` contract unchanged while keeping
provider/model provenance, preserved explicit amounts, confidence caveat, and
disagreement metadata in ``ExtractionRunResult`` / ``VerifiedEventRecord`` so
existing Pydantic models and ``schemas/events.schema.json`` remain strictly intact.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

try:
    from .event_extraction import build_prompt, extract_segments
    from .event_models import EventsDocument, ExtractedEvent
    from .providers import (
        ExtractionProvider,
        get_extraction_provider,
        get_llm_mode,
    )
except ImportError:
    from event_extraction import build_prompt, extract_segments
    from event_models import EventsDocument, ExtractedEvent
    from providers import (
        ExtractionProvider,
        get_extraction_provider,
        get_llm_mode,
    )

CONFIDENCE_NOTE = (
    "Model-reported confidence is an uncalibrated estimate, not verified accuracy. "
    "Human review is required."
)

# Hindi/Hinglish pronouns and common non-geographic words that 3B models can
# misclassify as locations (e.g. "Maine" = "I" confused with the US state).
HINGLISH_NON_LOCATION_WORDS: frozenset[str] = frozenset(
    {
        "maine",
        "main",
        "mujhe",
        "mera",
        "meri",
        "mere",
        "usne",
        "unhone",
        "tumne",
        "aapne",
        "humne",
        "woh",
        "yeh",
        "yahan",
        "wahan",
        "kahan",
        "abhi",
        "kal",
        "parso",
        "aaj",
        "bhai",
        "yaar",
        "sir",
        "ji",
        "ko",
        "se",
        "ne",
        "me",
        "mein",
        "ghar",
    }
)

# Currency-anchored or unit-anchored monetary patterns (avoids matching years
# like 2026, OTPs, dates, or bare identifiers).
_AMOUNT_WITH_PREFIX = re.compile(
    r"(?:₹|rs\.?|inr)\s*(\d[\d,]*(?:\.\d+)?)\s*(k|lakh|crore)?\b",
    re.IGNORECASE,
)
_AMOUNT_WITH_SUFFIX = re.compile(
    r"\b(\d[\d,]*(?:\.\d+)?)\s*(k|lakh|crore|rupees?|rupaye|rs\.?|inr)\b",
    re.IGNORECASE,
)
_AMOUNT_WITH_VERB = re.compile(
    r"\b(?:sent|paid|transferred|transfer(?:red)?|debited|credited|received)\s+(\d[\d,]*(?:\.\d+)?)\b",
    re.IGNORECASE,
)
_HINDI_WORD_AMOUNT = (
    (re.compile(r"\bdedh\s+lakh\b", re.IGNORECASE), 150000),
    (re.compile(r"\bpachaas\s+hazaar\b", re.IGNORECASE), 50000),
    (re.compile(r"\bpaanch\s+hazaar\b", re.IGNORECASE), 5000),
    (re.compile(r"\bek\s+lakh\b", re.IGNORECASE), 100000),
    (re.compile(r"\bdas\s+hazaar\b", re.IGNORECASE), 10000),
)


@dataclass(frozen=True)
class VerifiedEventRecord:
    """Provenance, amount, and cross-check review metadata for a validated event."""

    event_id: str
    provider: str
    model_name: str
    amount: int | None = None
    needs_review: bool = False
    disagreement_note: str | None = None
    confidence_note: str = CONFIDENCE_NOTE
    alternate_extractions: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class ExtractionRunResult:
    """Output wrapper keeping ``EventsDocument`` unchanged alongside provenance."""

    document: EventsDocument
    records: list[VerifiedEventRecord] = field(default_factory=list)
    dropped: list[dict[str, str]] = field(default_factory=list)
    mode: str = "single"
    providers_used: list[dict[str, str]] = field(default_factory=list)


def _scale_amount(raw_num: str, suffix: str) -> int | None:
    try:
        value = float(raw_num.replace(",", ""))
    except ValueError:
        return None
    if value <= 0:
        return None
    sfx = suffix.lower()
    if sfx == "k":
        value *= 1000
    elif sfx == "lakh":
        value *= 100000
    elif sfx == "crore":
        value *= 10000000
    return int(round(value))


def extract_explicit_amount(text: str) -> int | None:
    """Extract an explicit monetary amount from text; returns None if absent."""
    if not text:
        return None
    for pat in (_AMOUNT_WITH_PREFIX, _AMOUNT_WITH_SUFFIX):
        match = pat.search(text)
        if match:
            scaled = _scale_amount(match.group(1), match.group(2) or "")
            if scaled is not None:
                return scaled
    verb_match = _AMOUNT_WITH_VERB.search(text)
    if verb_match:
        scaled = _scale_amount(verb_match.group(1), "")
        if scaled is not None:
            return scaled
    for pat, amount in _HINDI_WORD_AMOUNT:
        if pat.search(text):
            return amount
    return None


def _segment_key(event: ExtractedEvent) -> tuple[str, str | None, str | None]:
    return (
        event.source.evidence_id,
        event.source.transcript_id,
        event.source.segment_id,
    )


def _validate_single_event(
    raw_event: Any,
    segment_lookup: dict[tuple[str, str], dict[str, Any]],
) -> tuple[ExtractedEvent | None, int | None, list[str], str | None]:
    """Validate one event against ``ExtractedEvent`` and exact source pointers.

    Returns ``(event, amount, review_notes, drop_error)``.
    Original model ``confidence`` is always preserved verbatim.
    """
    if not isinstance(raw_event, dict):
        return None, None, [], "event is not a JSON object"

    candidate = dict(raw_event)
    candidate["event_id"] = str(uuid.uuid4())
    candidate["review_status"] = "pending"

    try:
        event = ExtractedEvent.model_validate(candidate)
    except ValidationError as exc:
        return None, None, [], f"schema validation failed: {exc.error_count()} error(s)"

    source = event.source
    if not source.transcript_id or not source.segment_id:
        return None, None, [], "missing transcript_id or segment_id in source pointer"

    original = segment_lookup.get((source.transcript_id, source.segment_id))
    if original is None:
        return None, None, [], f"unknown source segment ({source.transcript_id}, {source.segment_id})"

    expected_ev_id = original.get("evidence_id", original["transcript_id"])
    if source.evidence_id != expected_ev_id:
        return None, None, [], f"evidence_id mismatch (expected {expected_ev_id})"

    if source.quote not in original["text"]:
        return None, None, [], "source quote not found verbatim in original segment"

    if source.start_time != original.get("start_time") or source.end_time != original.get("end_time"):
        return None, None, [], "source timestamps do not match original segment"

    review_notes: list[str] = []

    # Guard against Hindi/Hinglish pronouns or unsupported locations.
    if event.location is not None:
        loc_clean = event.location.strip()
        loc_low = loc_clean.lower()
        if not loc_clean or loc_low in HINGLISH_NON_LOCATION_WORDS:
            review_notes.append(
                f"Cleared non-location/pronoun '{event.location}' from location field."
            )
            event = event.model_copy(update={"location": None})
        elif loc_low not in original["text"].lower():
            review_notes.append(
                f"Cleared unsupported location '{event.location}' not present in source segment."
            )
            event = event.model_copy(update={"location": None})

    # Preserve explicit amount from description/quote without inventing absent values.
    desc_amount = extract_explicit_amount(event.description)
    quote_amount = extract_explicit_amount(source.quote)
    amount = desc_amount if desc_amount is not None else quote_amount

    if quote_amount is not None and desc_amount is None:
        review_notes.append(
            f"Explicit amount {quote_amount} in source quote was omitted from description; review required."
        )

    return event, amount, review_notes, None


def extract_events_with_provider(
    transcript_data: dict[str, Any],
    provider: ExtractionProvider,
    *,
    max_segments_per_batch: int = 10,
) -> ExtractionRunResult:
    """Extract validated events sequentially in bounded batches using ``provider``.

    Events with invalid JSON schema or invalid/missing source pointers are
    dropped and recorded in ``result.dropped``. Model confidence is preserved
    verbatim and flagged as uncalibrated via ``CONFIDENCE_NOTE``.
    """
    if max_segments_per_batch <= 0:
        raise ValueError("max_segments_per_batch must be positive.")

    segments = extract_segments(transcript_data)
    if not segments:
        return ExtractionRunResult(
            document=EventsDocument(events=[]),
            providers_used=[{"provider": provider.provider_name, "model": provider.model_name}],
        )

    segment_lookup = {
        (seg["transcript_id"], seg["segment_id"]): seg for seg in segments
    }
    valid_events: list[ExtractedEvent] = []
    records: list[VerifiedEventRecord] = []
    dropped: list[dict[str, str]] = []

    for start in range(0, len(segments), max_segments_per_batch):
        batch = segments[start : start + max_segments_per_batch]
        prompt = build_prompt(batch)
        raw_response = provider.generate(prompt)

        try:
            parsed = json.loads(raw_response)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"Provider '{provider.provider_name}' returned invalid JSON."
            ) from exc

        if not isinstance(parsed, dict) or not isinstance(parsed.get("events"), list):
            raise ValueError(
                f"Provider '{provider.provider_name}' response must contain an 'events' list."
            )

        for raw_event in parsed["events"]:
            event, amount, review_notes, error = _validate_single_event(
                raw_event, segment_lookup
            )
            if error is not None or event is None:
                dropped.append(
                    {
                        "provider": provider.provider_name,
                        "model": provider.model_name,
                        "reason": error or "invalid event",
                    }
                )
                continue
            valid_events.append(event)
            records.append(
                VerifiedEventRecord(
                    event_id=event.event_id,
                    provider=provider.provider_name,
                    model_name=provider.model_name,
                    amount=amount,
                    needs_review=bool(review_notes),
                    disagreement_note="; ".join(review_notes) if review_notes else None,
                    confidence_note=CONFIDENCE_NOTE,
                )
            )

    return ExtractionRunResult(
        document=EventsDocument(events=valid_events),
        records=records,
        dropped=dropped,
        mode="single",
        providers_used=[{"provider": provider.provider_name, "model": provider.model_name}],
    )


def _compare_events(
    first: ExtractedEvent,
    first_rec: VerifiedEventRecord,
    second: ExtractedEvent,
    second_rec: VerifiedEventRecord,
) -> list[str]:
    """Compare key fields between two models' extractions for the same segment."""
    diffs: list[str] = []

    if first.event_type.strip().lower() != second.event_type.strip().lower():
        diffs.append(f"event_type ({first.event_type} vs {second.event_type})")

    if first_rec.amount != second_rec.amount:
        diffs.append(
            f"amount ({first_rec.amount if first_rec.amount is not None else 'none'} vs "
            f"{second_rec.amount if second_rec.amount is not None else 'none'})"
        )

    ts_a = (
        first.event_date.isoformat() if first.event_date else None,
        first.source.start_time,
        first.source.end_time,
    )
    ts_b = (
        second.event_date.isoformat() if second.event_date else None,
        second.source.start_time,
        second.source.end_time,
    )
    if ts_a != ts_b:
        diffs.append(f"timestamp ({ts_a} vs {ts_b})")

    ent_a = sorted({a.strip().lower() for a in first.actors if a.strip()})
    ent_b = sorted({a.strip().lower() for a in second.actors if a.strip()})
    if ent_a != ent_b:
        diffs.append(f"entities ({ent_a} vs {ent_b})")

    loc_a = first.location.strip().lower() if first.location else None
    loc_b = second.location.strip().lower() if second.location else None
    if loc_a != loc_b:
        diffs.append(f"location ({first.location or 'none'} vs {second.location or 'none'})")

    src_a = (
        first.source.evidence_id,
        first.source.transcript_id,
        first.source.segment_id,
        first.source.quote,
    )
    src_b = (
        second.source.evidence_id,
        second.source.transcript_id,
        second.source.segment_id,
        second.source.quote,
    )
    if src_a != src_b:
        diffs.append("evidence_source (quote or pointer differs)")

    return diffs


def _pick_best_match(
    primary_ev: ExtractedEvent,
    primary_rec: VerifiedEventRecord,
    available_candidates: list[tuple[ExtractedEvent, VerifiedEventRecord]],
) -> tuple[int, list[str]] | None:
    """Select the closest unmatched secondary event within the same segment."""
    if not available_candidates:
        return None
    best_idx = 0
    best_diffs = _compare_events(
        primary_ev, primary_rec, available_candidates[0][0], available_candidates[0][1]
    )
    for idx in range(1, len(available_candidates)):
        sec_ev, sec_rec = available_candidates[idx]
        diffs = _compare_events(primary_ev, primary_rec, sec_ev, sec_rec)
        if len(diffs) < len(best_diffs):
            best_idx = idx
            best_diffs = diffs
    return best_idx, best_diffs


def cross_check_events(
    primary: ExtractionRunResult,
    secondary: ExtractionRunResult,
) -> ExtractionRunResult:
    """Compare two sequential provider runs using 1-to-1 per-segment matching.

    Never matches unrelated events from different segments merely because
    their timestamps are close. Always preserves both outputs and flags
    disagreements for human review.
    """
    sec_by_key: dict[
        tuple[str, str | None, str | None],
        list[tuple[ExtractedEvent, VerifiedEventRecord]],
    ] = {}
    for ev, rec in zip(secondary.document.events, secondary.records):
        sec_by_key.setdefault(_segment_key(ev), []).append((ev, rec))

    merged_events: list[ExtractedEvent] = []
    merged_records: list[VerifiedEventRecord] = []
    matched_secondary_ids: set[str] = set()

    for ev, rec in zip(primary.document.events, primary.records):
        key = _segment_key(ev)
        available = [
            pair for pair in sec_by_key.get(key, []) if pair[0].event_id not in matched_secondary_ids
        ]
        merged_events.append(ev)

        if not available:
            notes = [
                n
                for n in (
                    rec.disagreement_note,
                    f"Only extracted by {rec.provider} ({rec.model_name}); "
                    "second model produced no matching event for this segment.",
                )
                if n
            ]
            merged_records.append(
                VerifiedEventRecord(
                    event_id=ev.event_id,
                    provider=rec.provider,
                    model_name=rec.model_name,
                    amount=rec.amount,
                    needs_review=True,
                    disagreement_note="; ".join(notes),
                    confidence_note=CONFIDENCE_NOTE,
                )
            )
            continue

        best_idx, diffs = _pick_best_match(ev, rec, available)  # type: ignore[misc]
        sec_ev, sec_rec = available[best_idx]
        matched_secondary_ids.add(sec_ev.event_id)

        prior_notes = [n for n in (rec.disagreement_note, sec_rec.disagreement_note) if n]
        if not diffs and not prior_notes:
            merged_records.append(
                VerifiedEventRecord(
                    event_id=ev.event_id,
                    provider=f"{rec.provider}+{sec_rec.provider}",
                    model_name=f"{rec.model_name} | {sec_rec.model_name}",
                    amount=rec.amount,
                    needs_review=False,
                    confidence_note=CONFIDENCE_NOTE,
                )
            )
        else:
            all_notes = list(prior_notes)
            if diffs:
                all_notes.append("Models disagree on: " + "; ".join(diffs))
            merged_records.append(
                VerifiedEventRecord(
                    event_id=ev.event_id,
                    provider=f"{rec.provider}+{sec_rec.provider}",
                    model_name=f"{rec.model_name} | {sec_rec.model_name}",
                    amount=rec.amount,
                    needs_review=True,
                    disagreement_note="; ".join(all_notes),
                    confidence_note=CONFIDENCE_NOTE,
                    alternate_extractions=[
                        {
                            "provider": sec_rec.provider,
                            "model_name": sec_rec.model_name,
                            "amount": sec_rec.amount,
                            "event": sec_ev.model_dump(mode="json"),
                        }
                    ],
                )
            )

    for sec_ev, sec_rec in zip(secondary.document.events, secondary.records):
        if sec_ev.event_id in matched_secondary_ids:
            continue
        merged_events.append(sec_ev)
        notes = [
            n
            for n in (
                sec_rec.disagreement_note,
                f"Only extracted by {sec_rec.provider} ({sec_rec.model_name}); "
                "primary model produced no matching event for this segment.",
            )
            if n
        ]
        merged_records.append(
            VerifiedEventRecord(
                event_id=sec_ev.event_id,
                provider=sec_rec.provider,
                model_name=sec_rec.model_name,
                amount=sec_rec.amount,
                needs_review=True,
                disagreement_note="; ".join(notes),
                confidence_note=CONFIDENCE_NOTE,
            )
        )

    return ExtractionRunResult(
        document=EventsDocument(events=merged_events),
        records=merged_records,
        dropped=primary.dropped + secondary.dropped,
        mode="cross_check",
        providers_used=primary.providers_used + secondary.providers_used,
    )


def run_configured_extraction(
    transcript_data: dict[str, Any],
    *,
    primary: ExtractionProvider | None = None,
    secondary: ExtractionProvider | None = None,
    mode: str | None = None,
    max_segments_per_batch: int = 10,
) -> ExtractionRunResult:
    """Run extraction sequentially in ``single`` or ``cross_check`` mode."""
    resolved_mode = get_llm_mode(mode)
    primary_provider = primary or get_extraction_provider()
    first_result = extract_events_with_provider(
        transcript_data,
        primary_provider,
        max_segments_per_batch=max_segments_per_batch,
    )
    if resolved_mode == "single":
        return first_result

    if secondary is None:
        fallback_name = "gemini" if primary_provider.provider_name == "ollama" else "ollama"
        secondary = get_extraction_provider(fallback_name)

    # Sequential execution only — never run two LLM models concurrently on GPU.
    second_result = extract_events_with_provider(
        transcript_data,
        secondary,
        max_segments_per_batch=max_segments_per_batch,
    )
    return cross_check_events(first_result, second_result)
