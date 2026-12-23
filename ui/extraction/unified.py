"""Thin adapter bridging the live UI claim pipeline with ``modules/extraction``.

Reuses Himani's ``event_extraction`` (``extract_segments``, ``validate_events``,
``load_prompt``) and ``modules.extraction.providers`` (``OllamaProvider`` /
optional ``GeminiProvider``) without duplicating extraction logic, modifying
shared JSON contracts, or running both extractors on the same evidence.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Mapping, Optional

from modules.extraction.event_extraction import (
    extract_events,
    extract_segments,
)
from modules.extraction.event_models import EventsDocument
from modules.extraction.providers import (
    ExtractionProvider,
    ProviderError,
    get_extraction_provider,
)
from ui.contracts.schemas import Claim, Event
from ui.extraction.places import canonical, find_places

_AMOUNT_RE = re.compile(r"(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d+)?)\b|\b([\d,]{3,})\s*(?:rupees|rs\.?|inr)\b", re.I)


def events_to_transcript_payload(case_id: str, events: list[Event]) -> dict[str, Any]:
    """Convert UI ``Event`` records into Himani's ``transcripts`` input contract.

    Genuine ``transcript_id`` / ``segment`` values are preserved verbatim.
    When an event has no original transcript/segment ID (e.g. non-audio rows),
    clearly prefixed synthetic adapter IDs (``ADAPTER_T_`` / ``ADAPTER_SEG_``)
    are generated so downstream consumers never mistake them for original IDs.
    """
    grouped: dict[str, dict[str, Any]] = {}
    for ev in events:
        tr_id = ev.source.transcript_id or f"ADAPTER_T_{ev.source.evidence_id}"
        seg_id = getattr(ev.source, "segment", None) or getattr(ev.source, "segment_id", None) or f"ADAPTER_SEG_{ev.event_id}"
        bucket = grouped.setdefault(
            tr_id,
            {
                "transcript_id": tr_id,
                "evidence_id": ev.source.evidence_id,
                "segments": [],
            },
        )
        start = float(ev.source.audio_start) if ev.source.audio_start is not None else 0.0
        end = float(ev.source.audio_end) if ev.source.audio_end is not None else start
        if end < start:
            end = start
        bucket["segments"].append(
            {
                "segment_id": seg_id,
                "evidence_id": ev.source.evidence_id,
                "text": ev.text,
                "start_time": start,
                "end_time": end,
            }
        )
    return {
        "schema_version": "1.0",
        "case_id": case_id,
        "transcripts": list(grouped.values()),
    }


def extract_events_unified(
    transcript_data: dict[str, Any],
    *,
    provider: Optional[ExtractionProvider] = None,
    provider_name: Optional[str] = None,
    allow_external_synthetic: bool = False,
) -> tuple[EventsDocument, dict[str, Any]]:
    """Run ``modules/extraction/event_extraction`` via the shared provider interface."""
    segments = extract_segments(transcript_data)
    active_provider = provider or get_extraction_provider(
        provider_name=provider_name,
        allow_external_synthetic=allow_external_synthetic,
    )

    def _llm_call(prompt: str) -> str:
        raw_text = active_provider.generate(prompt)
        cleaned = raw_text.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
            cleaned = re.sub(r"\s*```$", "", cleaned)
        return cleaned

    validated = extract_events(transcript_data, _llm_call)
    meta = {
        "provider": active_provider.provider_name,
        "model": active_provider.model_name,
        "segment_count": len(segments),
        "event_count": len(validated.events),
    }
    return validated, meta


def map_events_doc_to_claims(
    doc: EventsDocument,
    events: list[Event],
) -> dict[str, list[Claim]]:
    """Map validated ``EventsDocument`` entries back onto matching UI ``Event.claims``.

    Preserves exact ``event_id`` / ``transcript_id`` / ``segment_id`` linkage and
    verifies every quote is a substring of the source event text.
    """
    by_seg: dict[tuple[str, str], Event] = {}
    for ev in events:
        tr_id = ev.source.transcript_id or f"ADAPTER_T_{ev.source.evidence_id}"
        seg_id = getattr(ev.source, "segment", None) or getattr(ev.source, "segment_id", None) or f"ADAPTER_SEG_{ev.event_id}"
        by_seg[(tr_id, seg_id)] = ev

    out: dict[str, list[Claim]] = {}
    for extracted in doc.events:
        src = extracted.source
        target = by_seg.get((src.transcript_id or "", src.segment_id or ""))
        if target is None:
            continue
        quote = src.quote.strip()
        if not quote or quote.lower() not in target.text.lower():
            continue

        bucket = out.setdefault(target.event_id, [])
        seen = {(c.kind, c.value) for c in bucket}

        if extracted.location:
            canon = canonical(extracted.location)
            if canon and any(h.place == canon for h in find_places(quote)):
                if ("location", canon) not in seen:
                    bucket.append(
                        Claim(
                            kind="location",
                            value=canon,
                            quote=quote,
                            explicit=True,
                            extractor="llm",
                            cached=False,
                        )
                    )
                    seen.add(("location", canon))

        amt_match = _AMOUNT_RE.search(extracted.description or "") or _AMOUNT_RE.search(quote)
        if amt_match:
            digits = (amt_match.group(1) or amt_match.group(2) or "").replace(",", "")
            try:
                val = str(int(round(float(digits))))
            except ValueError:
                val = ""
            if val and int(val) > 0 and ("amount_sent", val) not in seen:
                bucket.append(
                    Claim(
                        kind="amount_sent",
                        value=val,
                        quote=quote,
                        explicit=True,
                        extractor="llm",
                        cached=False,
                    )
                )
                seen.add(("amount_sent", val))
    return out


def unified_claims(
    events: list[Event],
    *,
    provider: Optional[ExtractionProvider] = None,
    log: Optional[list[str]] = None,
) -> tuple[dict[str, list[Claim]], dict[str, Any]]:
    """Extract claims for UI ``Event`` objects via ``modules/extraction``."""
    notes = log if log is not None else []
    if not events:
        return {}, {"provider": None, "model": None, "segment_count": 0, "event_count": 0}
    case_id = events[0].case_id
    payload = events_to_transcript_payload(case_id, events)
    doc, meta = extract_events_unified(payload, provider=provider)
    claims_map = map_events_doc_to_claims(doc, events)
    notes.append(
        f"unified extraction ({meta['provider']}/{meta['model']}): "
        f"{meta['segment_count']} segment(s) -> {meta['event_count']} validated event(s)"
    )
    return claims_map, meta


def should_use_unified_backend(mode: str) -> bool:
    """Return True when caller or env explicitly selects the unified extraction backend."""
    if mode == "unified":
        return True
    if mode == "llm":
        return os.environ.get("SACHSAAR_EXTRACTION_BACKEND", "").strip().lower() == "unified"
    return False
