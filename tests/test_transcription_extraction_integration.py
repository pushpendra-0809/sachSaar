"""Integration tests between Priyanshu's transcription adapter and Himani's event extraction."""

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
    load_transcripts,
)
from modules.extraction.event_models import EventsDocument
from modules.transcription.adapter import (
    TranscriptReviewError,
    to_extraction_format,
)


def _synthetic_reviewed_transcript() -> dict:
    """Synthetic reviewed transcript matching modules/transcription/transcribe.py output."""
    return {
        "evidence_id": "EV-SYNTH-001",
        "audio_file": "synthetic_call.wav",
        "audio_sha256": "0" * 64,
        "language_detected": "hi",
        "segments": [
            {
                "segment_id": "SEG_001",
                "start": 1.5,
                "end": 4.2,
                "raw_text": "Kal shaam 6 baje maine payment bheja.",
                "display_text": "Kal shaam 6 baje maine payment bheja.",
                "review_status": "reviewed",
            },
            {
                "segment_id": "SEG_002",
                "start": 4.2,
                "end": 7.8,
                "raw_text": "Uske baad confirmation message aaya.",
                "display_text": "Uske baad confirmation message aaya.",
                "review_status": "reviewed",
            },
        ],
    }


class TestTranscriptionExtractionIntegration(unittest.TestCase):
    def test_adapter_output_normalizes_and_preserves_provenance(self) -> None:
        adapted = to_extraction_format(_synthetic_reviewed_transcript())
        segments = extract_segments(adapted)

        self.assertEqual(len(segments), 2)
        first, second = segments

        self.assertEqual(first["evidence_id"], "EV-SYNTH-001")
        self.assertEqual(first["transcript_id"], "T_EV-SYNTH-001")
        self.assertEqual(first["segment_id"], "SEG_001")
        self.assertEqual(first["text"], "Kal shaam 6 baje maine payment bheja.")
        self.assertEqual(first["start_time"], 1.5)
        self.assertEqual(first["end_time"], 4.2)

        self.assertEqual(second["evidence_id"], "EV-SYNTH-001")
        self.assertEqual(second["transcript_id"], "T_EV-SYNTH-001")
        self.assertEqual(second["segment_id"], "SEG_002")
        self.assertEqual(second["text"], "Uske baad confirmation message aaya.")
        self.assertEqual(second["start_time"], 4.2)
        self.assertEqual(second["end_time"], 7.8)

    def test_end_to_end_extraction_with_adapter_output(self) -> None:
        adapted = to_extraction_format(_synthetic_reviewed_transcript())
        captured_prompts: list[str] = []

        def mock_llm(prompt: str) -> str:
            captured_prompts.append(prompt)
            return json.dumps(
                {
                    "schema_version": "1.0",
                    "events": [
                        {
                            "event_id": "LLM-TMP-1",
                            "event_type": "payment",
                            "description": "Speaker sent a payment in the evening.",
                            "actors": ["Speaker"],
                            "location": None,
                            "event_date": None,
                            "date_precision": "relative",
                            "confidence": 0.91,
                            "source": {
                                "evidence_id": "EV-SYNTH-001",
                                "transcript_id": "T_EV-SYNTH-001",
                                "segment_id": "SEG_001",
                                "quote": "Kal shaam 6 baje maine payment bheja.",
                                "start_time": 1.5,
                                "end_time": 4.2,
                            },
                            "review_status": "approved",
                        }
                    ],
                },
                ensure_ascii=False,
            )

        events_doc = extract_events(adapted, mock_llm)

        self.assertEqual(len(captured_prompts), 1)
        self.assertIn("EV-SYNTH-001", captured_prompts[0])
        self.assertIn("T_EV-SYNTH-001", captured_prompts[0])
        self.assertIn("SEG_001", captured_prompts[0])

        self.assertIsInstance(events_doc, EventsDocument)
        self.assertEqual(len(events_doc.events), 1)
        event = events_doc.events[0]

        self.assertEqual(event.review_status, "pending")
        self.assertEqual(str(uuid.UUID(event.event_id, version=4)), event.event_id)
        self.assertEqual(event.source.evidence_id, "EV-SYNTH-001")
        self.assertEqual(event.source.transcript_id, "T_EV-SYNTH-001")
        self.assertEqual(event.source.segment_id, "SEG_001")
        self.assertEqual(event.source.quote, "Kal shaam 6 baje maine payment bheja.")
        self.assertEqual(event.source.start_time, 1.5)
        self.assertEqual(event.source.end_time, 4.2)

    def test_swapped_evidence_and_transcript_id_rejected(self) -> None:
        adapted = to_extraction_format(_synthetic_reviewed_transcript())

        def mock_llm_wrong_evidence_id(_: str) -> str:
            return json.dumps(
                {
                    "schema_version": "1.0",
                    "events": [
                        {
                            "event_id": "LLM-TMP-1",
                            "event_type": "payment",
                            "description": "Speaker sent a payment.",
                            "actors": ["Speaker"],
                            "location": None,
                            "event_date": None,
                            "date_precision": "relative",
                            "confidence": 0.9,
                            "source": {
                                # Incorrectly uses transcript_id instead of evidence_id.
                                "evidence_id": "T_EV-SYNTH-001",
                                "transcript_id": "T_EV-SYNTH-001",
                                "segment_id": "SEG_001",
                                "quote": "Kal shaam 6 baje maine payment bheja.",
                                "start_time": 1.5,
                                "end_time": 4.2,
                            },
                            "review_status": "pending",
                        }
                    ],
                },
                ensure_ascii=False,
            )

        with self.assertRaises(ValueError):
            extract_events(adapted, mock_llm_wrong_evidence_id)

    def test_unreviewed_transcript_blocked_by_adapter(self) -> None:
        raw = _synthetic_reviewed_transcript()
        raw["segments"][0]["review_status"] = "pending"
        with self.assertRaises(TranscriptReviewError):
            to_extraction_format(raw)

    def test_raw_cached_asr_transcript_rejected_without_adapter(self) -> None:
        asr_path = (
            PROJECT_ROOT
            / "data"
            / "synthetic_cases"
            / "transcripts"
            / "207b7953ef7b6c9dbbb36072abd4b7759cb3c7b3649829de6b22ff86fca68e3b__faster-whisper__small.json"
        )
        raw_asr = load_transcripts(asr_path)
        self.assertNotIn("transcripts", raw_asr)
        with self.assertRaises(ValueError) as ctx:
            extract_segments(raw_asr)
        self.assertIn("transcripts", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
