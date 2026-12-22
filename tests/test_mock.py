"""Deterministic mock end-to-end tests for Event Extraction."""

import json
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

from pydantic import ValidationError

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from modules.extraction.event_extraction import (
    DEFAULT_TRANSCRIPT_PATH,
    extract_events,
    load_transcripts,
    save_events,
)
from modules.extraction.event_models import EventsDocument


def build_mock_response(events: list[dict]) -> str:
    return json.dumps(
        {
            "schema_version": "1.0",
            "events": events,
        },
        ensure_ascii=False,
    )


def sample_mock_events() -> list[dict]:
    return [
        {
            "event_id": "LLM-PLACEHOLDER-1",
            "event_type": "travel",
            "description": "Speaker went to the market in the evening.",
            "actors": ["Speaker"],
            "location": "Market",
            "event_date": None,
            "date_precision": "relative",
            "confidence": 0.95,
            "source": {
                "evidence_id": "T001",
                "transcript_id": "T001",
                "segment_id": "S001",
                "quote": "Main 15 December ko shaam 6 baje market gaya tha.",
                "start_time": 0.0,
                "end_time": 4.5,
            },
            # Intentionally non-pending to verify application enforces "pending".
            "review_status": "approved",
        },
        {
            "event_id": "LLM-PLACEHOLDER-2",
            "event_type": "return",
            "description": "Speaker returned home at 7 PM.",
            "actors": ["Speaker"],
            "location": "Home",
            "event_date": None,
            "date_precision": "relative",
            "confidence": 0.9,
            "source": {
                "evidence_id": "T001",
                "transcript_id": "T001",
                "segment_id": "S002",
                "quote": "Uske baad main 7 baje ghar wapas aaya.",
                "start_time": 4.5,
                "end_time": 8.0,
            },
            "review_status": "rejected",
        },
    ]


class TestMockEventExtraction(unittest.TestCase):
    def setUp(self) -> None:
        self.transcript_data = load_transcripts(DEFAULT_TRANSCRIPT_PATH)

    def test_full_mock_extraction_pipeline(self) -> None:
        captured_prompts: list[str] = []

        def mock_llm_call(prompt: str) -> str:
            captured_prompts.append(prompt)
            return build_mock_response(sample_mock_events())

        events_doc = extract_events(self.transcript_data, mock_llm_call)

        # 1. Prompt generation verified
        self.assertEqual(len(captured_prompts), 1)
        prompt = captured_prompts[0]
        self.assertNotIn("{transcript_segments}", prompt)
        self.assertIn("T001", prompt)
        self.assertIn("S001", prompt)
        self.assertIn("S002", prompt)
        self.assertIn(
            "Main 15 December ko shaam 6 baje market gaya tha.",
            prompt,
        )

        # 2. JSON parsing + 3. Pydantic validation verified
        self.assertIsInstance(events_doc, EventsDocument)
        self.assertEqual(events_doc.schema_version, "1.0")
        self.assertEqual(len(events_doc.events), 2)

        # 4. UUID generation verified (valid, unique, replaces LLM placeholder IDs)
        event_ids = [event.event_id for event in events_doc.events]
        self.assertEqual(len(set(event_ids)), 2)
        for event_id in event_ids:
            parsed_uuid = uuid.UUID(event_id, version=4)
            self.assertEqual(str(parsed_uuid), event_id)
        self.assertNotIn("LLM-PLACEHOLDER-1", event_ids)
        self.assertNotIn("LLM-PLACEHOLDER-2", event_ids)

        # 5. Source pointer verification preserved
        self.assertEqual(events_doc.events[0].source.evidence_id, "T001")
        self.assertEqual(events_doc.events[0].source.transcript_id, "T001")
        self.assertEqual(events_doc.events[0].source.segment_id, "S001")
        self.assertEqual(events_doc.events[0].source.start_time, 0.0)
        self.assertEqual(events_doc.events[0].source.end_time, 4.5)

        # 6. Pending human review status enforced
        for event in events_doc.events:
            self.assertEqual(event.review_status, "pending")

        # 7. Output serialization and round-trip verified
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_path = Path(tmp_dir) / "nested" / "events.json"
            written_path = save_events(events_doc, output_path)
            self.assertEqual(written_path, output_path)
            self.assertTrue(output_path.is_file())

            raw_json = json.loads(output_path.read_text(encoding="utf-8"))
            reloaded = EventsDocument.model_validate(raw_json)
            self.assertEqual(reloaded, events_doc)

    def test_empty_transcript_skips_llm_call(self) -> None:
        called = False

        def mock_llm_call(prompt: str) -> str:
            nonlocal called
            called = True
            return build_mock_response([])

        doc = extract_events({"schema_version": "1.0", "transcripts": []}, mock_llm_call)
        self.assertFalse(called)
        self.assertEqual(doc.events, [])

    def test_invalid_json_from_llm_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            extract_events(self.transcript_data, lambda _: "not valid json")

    def test_non_object_or_malformed_events_raise_value_error(self) -> None:
        for bad_response in (
            "[]",
            json.dumps({"schema_version": "1.0", "events": "not-a-list"}),
            json.dumps({"schema_version": "1.0", "events": ["not-an-object"]}),
        ):
            with self.subTest(bad_response=bad_response):
                with self.assertRaises(ValueError):
                    extract_events(self.transcript_data, lambda _, r=bad_response: r)

    def test_invalid_confidence_fails_pydantic_validation(self) -> None:
        events = sample_mock_events()[:1]
        events[0]["confidence"] = 1.5
        with self.assertRaises(ValidationError):
            extract_events(
                self.transcript_data,
                lambda _: build_mock_response(events),
            )

    def test_source_pointer_verification_rejects_tampering(self) -> None:
        cases = [
            ("quote", "Text not present in segment"),
            ("segment_id", "S999"),
            ("evidence_id", "WRONG-EV"),
            ("start_time", 1.0),
            ("end_time", 9.0),
        ]
        for field, bad_value in cases:
            events = sample_mock_events()[:1]
            events[0]["source"][field] = bad_value
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    extract_events(
                        self.transcript_data,
                        lambda _, e=events: build_mock_response(e),
                    )


if __name__ == "__main__":
    unittest.main()
