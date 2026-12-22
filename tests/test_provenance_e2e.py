"""End-to-end synthetic provenance continuity tests (Adapter -> Extraction -> Ingestion -> Flags -> UI).

Current baseline: feature/himani-adapter-validation (f06cf3a).
Unsupported gaps on this baseline are marked with @unittest.expectedFailure so
they are documented honestly without modifying other team members' modules.
"""

from __future__ import annotations

import json
import sys
import unittest
import uuid
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from modules.extraction.event_extraction import (
    extract_events,
    extract_segments,
    verify_source_pointers,
)
from modules.extraction.event_models import EventsDocument, ExtractedEvent, SourcePointer
from modules.flags.pipeline import run_events
from modules.ingestion.inputs import from_team_event
from modules.transcription.adapter import to_extraction_format
from ui.contracts.schemas import SourceRef as UISourceRef


def _synthetic_reviewed_transcript(*, transcript_id: str | None = None) -> dict:
    payload: dict = {
        "evidence_id": "EV-E2E-001",
        "audio_file": "synthetic_e2e_call.wav",
        "audio_sha256": "a" * 64,
        "language_detected": "hi",
        "segments": [
            {
                "segment_id": "SEG_001",
                "start": 2.0,
                "end": 5.5,
                "raw_text": "Maine 15000 bhej diye.",
                "display_text": "Maine 15000 bhej diye.",
                "review_status": "reviewed",
            }
        ],
    }
    if transcript_id is not None:
        payload["transcript_id"] = transcript_id
    return payload


def _extract_from_adapted(adapted: dict) -> tuple[EventsDocument, dict]:
    seg = adapted["transcripts"][0]["segments"][0]
    tr = adapted["transcripts"][0]

    def mock_llm(_: str) -> str:
        return json.dumps(
            {
                "schema_version": "1.0",
                "events": [
                    {
                        "event_id": "LLM-TMP-1",
                        "event_type": "payment",
                        "description": "Speaker stated a payment was sent.",
                        "actors": ["Speaker"],
                        "location": None,
                        "event_date": None,
                        "date_precision": "unknown",
                        "confidence": 0.9,
                        "source": {
                            "evidence_id": tr["evidence_id"],
                            "transcript_id": tr["transcript_id"],
                            "segment_id": seg["segment_id"],
                            "quote": seg["text"],
                            "start_time": seg["start_time"],
                            "end_time": seg["end_time"],
                        },
                        "review_status": "approved",
                    }
                ],
            },
            ensure_ascii=False,
        )

    doc = extract_events(adapted, mock_llm)
    return doc, doc.model_dump(mode="json")


class TestProvenanceE2E(unittest.TestCase):
    # ---- A. Transcription Adapter ----

    def test_adapter_missing_transcript_id_is_deterministic(self) -> None:
        adapted = to_extraction_format(_synthetic_reviewed_transcript())
        tr = adapted["transcripts"][0]
        seg = tr["segments"][0]

        self.assertEqual(tr["transcript_id"], "T_EV-E2E-001")
        self.assertEqual(tr["evidence_id"], "EV-E2E-001")
        self.assertEqual(seg["segment_id"], "SEG_001")
        self.assertEqual(seg["text"], "Maine 15000 bhej diye.")
        self.assertEqual(seg["start_time"], 2.0)
        self.assertEqual(seg["end_time"], 5.5)

    @unittest.expectedFailure
    def test_adapter_preserves_existing_transcript_id_gap(self) -> None:
        # Owner: Priyanshu (modules/transcription/adapter.py)
        # Currently always regenerates T_<evidence_id> instead of reusing input transcript_id.
        adapted = to_extraction_format(
            _synthetic_reviewed_transcript(transcript_id="TR-PERSISTED-42")
        )
        self.assertEqual(adapted["transcripts"][0]["transcript_id"], "TR-PERSISTED-42")

    # ---- B. Event Extraction ----

    def test_extraction_preserves_source_pointer_and_pending_status(self) -> None:
        adapted = to_extraction_format(_synthetic_reviewed_transcript())
        doc, _ = _extract_from_adapted(adapted)
        event = doc.events[0]

        self.assertEqual(str(uuid.UUID(event.event_id, version=4)), event.event_id)
        self.assertEqual(event.review_status, "pending")
        self.assertEqual(event.source.evidence_id, "EV-E2E-001")
        self.assertEqual(event.source.transcript_id, "T_EV-E2E-001")
        self.assertEqual(event.source.segment_id, "SEG_001")
        self.assertEqual(event.source.quote, "Maine 15000 bhej diye.")
        self.assertEqual(event.source.start_time, 2.0)
        self.assertEqual(event.source.end_time, 5.5)

    def test_verify_source_pointers_rejects_invalid_reference(self) -> None:
        adapted = to_extraction_format(_synthetic_reviewed_transcript())
        segments = extract_segments(adapted)
        bad_doc = EventsDocument(
            events=[
                ExtractedEvent(
                    event_id="E-BAD-1",
                    event_type="payment",
                    description="Tampered reference.",
                    confidence=0.8,
                    source=SourcePointer(
                        evidence_id="EV-WRONG",
                        transcript_id="T_EV-E2E-001",
                        segment_id="SEG_001",
                        quote="Maine 15000 bhej diye.",
                        start_time=2.0,
                        end_time=5.5,
                    ),
                )
            ]
        )
        with self.assertRaises(ValueError):
            verify_source_pointers(bad_doc, segments)

    # ---- C. Ingestion (from_team_event) ----

    def test_ingestion_maps_available_source_fields(self) -> None:
        adapted = to_extraction_format(_synthetic_reviewed_transcript())
        _, events_dict = _extract_from_adapted(adapted)
        raw_event = events_dict["events"][0]

        ev = from_team_event(raw_event, "SYNTH-E2E", "Asia/Kolkata", {})
        self.assertEqual(ev.event_id, raw_event["event_id"])
        self.assertEqual(ev.source.evidence_id, "EV-E2E-001")
        self.assertEqual(ev.source.segment, "SEG_001")
        self.assertEqual(ev.source.audio_start, 2.0)
        self.assertEqual(ev.source.audio_end, 5.5)
        self.assertEqual(ev.text, "Maine 15000 bhej diye.")
        self.assertEqual(ev.source_kind, "audio")

    @unittest.expectedFailure
    def test_ingestion_forwards_transcript_id_gap(self) -> None:
        # Owner: Pushpendra (modules/ingestion/inputs.py) + Himanshu (modules/timeline/models.py)
        # On f06cf3a, SourceRef has no transcript_id and from_team_event() drops it.
        adapted = to_extraction_format(_synthetic_reviewed_transcript())
        _, events_dict = _extract_from_adapted(adapted)
        ev = from_team_event(events_dict["events"][0], "SYNTH-E2E", "Asia/Kolkata", {})
        self.assertEqual(ev.source.transcript_id, "T_EV-E2E-001")

    # ---- D. Flags (run_events) ----

    def test_flags_pipeline_preserves_event_segment_timestamps_and_quote(self) -> None:
        adapted = to_extraction_format(_synthetic_reviewed_transcript())
        _, events_dict = _extract_from_adapted(adapted)
        raw_event = events_dict["events"][0]

        res = run_events(events_dict, {"case_id": "SYNTH-E2E", "synthetic": True})
        self.assertTrue(res.flags, "Expected missing_timestamp flag for undated event.")
        flag = res.flags[0]

        self.assertIn(raw_event["event_id"], flag.event_ids)
        self.assertEqual(flag.record_a.event_id, raw_event["event_id"])
        self.assertEqual(flag.record_a.segment, "SEG_001")
        self.assertEqual(flag.record_a.audio_start, 2.0)
        self.assertEqual(flag.record_a.audio_end, 5.5)
        self.assertEqual(flag.record_a.source_text, "Maine 15000 bhej diye.")

    @unittest.expectedFailure
    def test_flags_preserve_evidence_and_transcript_id_gap(self) -> None:
        # Owner: Himanshu (modules/flags/flags.py)
        # On f06cf3a, Record and Flag do not expose evidence_id / transcript_id.
        # Note: origin/main (0ea59c6) adds these fields on Record and Flag.
        adapted = to_extraction_format(_synthetic_reviewed_transcript())
        _, events_dict = _extract_from_adapted(adapted)
        res = run_events(events_dict, {"case_id": "SYNTH-E2E", "synthetic": True})
        flag = res.flags[0]
        self.assertEqual(flag.record_a.evidence_id, "EV-E2E-001")
        self.assertEqual(flag.record_a.transcript_id, "T_EV-E2E-001")

    # ---- E. UI Contracts ----

    def test_ui_source_ref_round_trips_supported_fields(self) -> None:
        ref = UISourceRef(
            evidence_id="EV-E2E-001",
            file="synthetic_e2e_call.wav",
            audio_start=2.0,
            audio_end=5.5,
        )
        restored = UISourceRef.model_validate(ref.model_dump())
        self.assertEqual(restored.evidence_id, "EV-E2E-001")
        self.assertEqual(restored.file, "synthetic_e2e_call.wav")
        self.assertEqual(restored.audio_start, 2.0)
        self.assertEqual(restored.audio_end, 5.5)

    @unittest.expectedFailure
    def test_ui_source_ref_round_trips_segment_gap(self) -> None:
        # Owner: Priyanshi (ui/contracts/schemas.py)
        # UI SourceRef does not currently define segment.
        ref = UISourceRef(
            evidence_id="EV-E2E-001",
            file="synthetic_e2e_call.wav",
            audio_start=2.0,
            audio_end=5.5,
            segment="SEG_001",
        )
        restored = UISourceRef.model_validate(ref.model_dump())
        self.assertEqual(restored.segment, "SEG_001")

    @unittest.expectedFailure
    def test_ui_source_ref_round_trips_transcript_id_gap(self) -> None:
        # Owner: Priyanshi (ui/contracts/schemas.py)
        # UI SourceRef does not currently define transcript_id.
        ref = UISourceRef(
            evidence_id="EV-E2E-001",
            file="synthetic_e2e_call.wav",
            audio_start=2.0,
            audio_end=5.5,
            segment="SEG_001",
            transcript_id="T_EV-E2E-001",
        )
        restored = UISourceRef.model_validate(ref.model_dump())
        self.assertEqual(restored.transcript_id, "T_EV-E2E-001")


if __name__ == "__main__":
    unittest.main()
