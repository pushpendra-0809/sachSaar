"""Integration tests for the unified extraction adapter (ui/extraction/unified.py)."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from modules.timeline.timeline import build_timeline
from modules.triage import run_triage
from modules.triage.adapter import from_result
from modules.triage.models import CaseContext, CaseEvent, CaseFlag, SourceFile
from ui.config import get_settings
from ui.contracts.schemas import CaseSettings, Event, SourceRef
from ui.extraction.extract import extract_claims
from ui.extraction.unified import (
    events_to_transcript_payload,
    extract_events_unified,
    map_events_doc_to_claims,
    unified_claims,
)
from ui.services.engine import run_rules


class _FakeProvider:
    provider_name = "ollama-mock"
    model_name = "llama3.2:3b-mock"

    def __init__(self, response: str | Exception) -> None:
        self._response = response
        self.calls = 0

    def generate(self, prompt: str) -> str:
        self.calls += 1
        if isinstance(self._response, Exception):
            raise self._response
        return self._response


def _sample_events() -> list[Event]:
    return [
        Event(
            event_id="EV_AUDIO_1",
            case_id="SYNTH_UNI",
            source_kind="audio",
            type="call_segment",
            sender="Speaker A",
            text="Maine 5000 rupees Rahul ko bhej diye Delhi se.",
            time_utc="2026-03-12T10:00:00Z",
            time_ist="2026-03-12T15:30:00+05:30",
            time_status="exact",
            source=SourceRef(
                evidence_id="E_AUD_1",
                file="call.wav",
                transcript_id="T_AUD_1",
                segment="SEG_001",
                audio_start=2.0,
                audio_end=6.0,
            ),
        ),
        Event(
            event_id="EV_CHAT_1",
            case_id="SYNTH_UNI",
            source_kind="chat",
            type="message",
            sender="Speaker A",
            text="I paid Rs 50000 from Mumbai.",
            time_utc="2026-03-12T10:05:00Z",
            time_ist="2026-03-12T15:35:00+05:30",
            time_status="exact",
            source=SourceRef(evidence_id="E_CHAT_1", file="chat.txt", line=4),
        ),
    ]


def _valid_llm_json() -> str:
    return json.dumps(
        {
            "events": [
                {
                    "event_id": "E1",
                    "event_type": "payment",
                    "description": "Speaker sent 5000 rupees to Rahul.",
                    "location": "Delhi",
                    "source": {
                        "evidence_id": "E_AUD_1",
                        "transcript_id": "T_AUD_1",
                        "segment_id": "ADAPTER_SEG_EV_AUDIO_1",
                        "quote": "Maine 5000 rupees Rahul ko bhej diye Delhi se.",
                        "start_time": 2.0,
                        "end_time": 6.0,
                    },
                    "confidence": 0.9,
                    "review_status": "pending",
                },
                {
                    "event_id": "E2",
                    "event_type": "payment",
                    "description": "Speaker paid Rs 50000 from Mumbai.",
                    "location": "Mumbai",
                    "source": {
                        "evidence_id": "E_CHAT_1",
                        "transcript_id": "ADAPTER_T_E_CHAT_1",
                        "segment_id": "ADAPTER_SEG_EV_CHAT_1",
                        "quote": "I paid Rs 50000 from Mumbai.",
                        "start_time": 0.0,
                        "end_time": 0.0,
                    },
                    "confidence": 0.85,
                    "review_status": "pending",
                },
            ]
        }
    )


def test_unified_claims_preserves_transcript_segment_and_flows_to_triage() -> None:
    events = _sample_events()
    provider = _FakeProvider(_valid_llm_json())
    log: list[str] = []
    claims_map, meta = unified_claims(events, provider=provider, log=log)

    assert provider.calls == 1
    assert meta["provider"] == "ollama-mock"
    assert meta["event_count"] == 2
    assert any(c.kind == "location" and c.value == "Delhi" for c in claims_map["EV_AUDIO_1"])
    assert any(c.kind == "amount_sent" and c.value == "5000" for c in claims_map["EV_AUDIO_1"])
    assert any(c.kind == "location" and c.value == "Mumbai" for c in claims_map["EV_CHAT_1"])
    assert any(c.kind == "amount_sent" and c.value == "50000" for c in claims_map["EV_CHAT_1"])

    for ev in events:
        ev.claims = claims_map.get(ev.event_id, [])

    tl = build_timeline(events)
    assert tl.all[0].source.transcript_id == "T_AUD_1"
    flags = run_rules("SYNTH_UNI", tl.all, CaseSettings(account_holder="Speaker A"))
    ctx = CaseContext(
        case_id="SYNTH_UNI",
        files=(
            SourceFile(evidence_id="E_AUD_1", file="call.wav", sha256="a" * 64),
            SourceFile(evidence_id="E_CHAT_1", file="chat.txt", sha256="b" * 64),
        ),
        events=tuple(
            CaseEvent(
                event_id=e.event_id,
                evidence_id=e.source.evidence_id,
                transcript_id=e.source.transcript_id,
                pointer=e.source.model_dump(exclude_none=True),
                kind=e.source_kind,
                text=e.text,
                time_utc=e.time_utc,
            )
            for e in tl.all
        ),
        flags=tuple(
            CaseFlag(
                flag_id=f.flag_id,
                rule="amount",
                reason=f.reason.inferred,
                event_ids=tuple(f.event_ids),
                support=60,
            )
            for f in flags
        ),
    )
    res = run_triage(ctx)
    assert res.execution_mode == "rule_only"


def test_extract_claims_unified_mode_uses_single_call_and_falls_back_on_error() -> None:
    events = _sample_events()
    settings = get_settings()
    log: list[str] = []

    provider = _FakeProvider(_valid_llm_json())
    with patch("ui.extraction.unified.get_extraction_provider", return_value=provider):
        used = extract_claims(events, "unified", settings, log)
    assert used == "unified"
    assert provider.calls == 1
    assert any(c.kind == "amount_sent" and c.value == "5000" for c in events[0].claims)

    # Malformed JSON -> clean fallback to regex
    events2 = _sample_events()
    bad_provider = _FakeProvider("not valid json {{{")
    log2: list[str] = []
    with patch("ui.extraction.unified.get_extraction_provider", return_value=bad_provider):
        used2 = extract_claims(events2, "unified", settings, log2)
    assert used2 == "regex"
    assert any("fell back to the regex extractor" in line for line in log2)

    # Provider timeout -> clean fallback to regex
    events3 = _sample_events()
    err_provider = _FakeProvider(TimeoutError("ollama timeout"))
    log3: list[str] = []
    with patch("ui.extraction.unified.get_extraction_provider", return_value=err_provider):
        used3 = extract_claims(events3, "unified", settings, log3)
    assert used3 == "regex"
    assert any("TimeoutError" in line for line in log3)


def test_payload_preserves_segment_and_transcript_ids() -> None:
    payload = events_to_transcript_payload("C1", _sample_events())
    assert payload["schema_version"] == "1.0"
    assert len(payload["transcripts"]) == 2
    aud = next(t for t in payload["transcripts"] if t["transcript_id"] == "T_AUD_1")
    assert aud["evidence_id"] == "E_AUD_1"
    assert aud["segments"][0]["segment_id"] == "ADAPTER_SEG_EV_AUDIO_1"
    doc = next(t for t in payload["transcripts"] if t["transcript_id"] == "ADAPTER_T_E_CHAT_1")
    assert doc["segments"][0]["segment_id"] == "ADAPTER_SEG_EV_CHAT_1"


def test_empty_valid_output_and_backstop_deduplication() -> None:
    events = _sample_events()
    settings = get_settings()
    empty_provider = _FakeProvider('{"events": []}')
    log: list[str] = []
    with patch("ui.extraction.unified.get_extraction_provider", return_value=empty_provider):
        used = extract_claims(events, "unified", settings, log)
    assert used == "unified"
    assert empty_provider.calls == 1
    # Ensure regex backstop produces no duplicate (kind, value) claims
    for ev in events:
        pairs = [(c.kind, c.value) for c in ev.claims]
        assert len(pairs) == len(set(pairs))


def test_valid_unified_claim_not_duplicated_by_regex_backstop() -> None:
    ev = Event(
        event_id="EV_UPI_1",
        case_id="SYNTH_UNI",
        source_kind="chat",
        type="message",
        sender="Speaker A",
        text="Paid Rs 5000 from Delhi to quickpay99@ybl.",
        time_utc="2026-03-12T10:00:00Z",
        time_ist="2026-03-12T15:30:00+05:30",
        time_status="exact",
        source=SourceRef(evidence_id="E_CHAT_1", file="chat.txt", line=2),
    )
    resp = json.dumps(
        {
            "events": [
                {
                    "event_id": "E1",
                    "event_type": "payment",
                    "description": "Paid Rs 5000 from Delhi.",
                    "location": "Delhi",
                    "source": {
                        "evidence_id": "E_CHAT_1",
                        "transcript_id": "ADAPTER_T_E_CHAT_1",
                        "segment_id": "ADAPTER_SEG_EV_UPI_1",
                        "quote": "Paid Rs 5000 from Delhi to quickpay99@ybl.",
                        "start_time": 0.0,
                        "end_time": 0.0,
                    },
                    "confidence": 0.9,
                    "review_status": "pending",
                }
            ]
        }
    )
    provider = _FakeProvider(resp)
    with patch("ui.extraction.unified.get_extraction_provider", return_value=provider):
        used = extract_claims([ev], "unified", get_settings(), [])
    assert used == "unified"
    pairs = [(c.kind, c.value) for c in ev.claims]
    assert len(pairs) == len(set(pairs))
    assert ("amount_sent", "5000") in pairs
    assert ("location", "Delhi") in pairs
    assert ("upi_id", "quickpay99@ybl") in pairs
