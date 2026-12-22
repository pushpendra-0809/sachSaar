"""Validation tests for Himani's Event Extraction Pydantic models and JSON schema."""

import json
import sys
import unittest
from pathlib import Path

from pydantic import ValidationError

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from modules.extraction.event_models import (
    EventsDocument,
    ExtractedEvent,
    SourcePointer,
)

EVENTS_SCHEMA_PATH = PROJECT_ROOT / "schemas" / "events.schema.json"


class TestEventModelsAndSchema(unittest.TestCase):
    def _sample_event_kwargs(self) -> dict:
        return {
            "event_id": "E001",
            "event_type": "travel",
            "description": "Speaker went to the market",
            "actors": ["Speaker"],
            "location": "Market",
            "event_date": None,
            "date_precision": "relative",
            "confidence": 0.95,
            "source": SourcePointer(
                evidence_id="T001",
                transcript_id="T001",
                segment_id="S001",
                quote="Main 15 December ko shaam 6 baje market gaya tha.",
                start_time=0.0,
                end_time=4.5,
            ),
        }

    def test_valid_extracted_event_defaults_pending(self) -> None:
        event = ExtractedEvent(**self._sample_event_kwargs())
        self.assertEqual(event.event_id, "E001")
        self.assertEqual(event.review_status, "pending")
        self.assertEqual(event.confidence, 0.95)
        self.assertEqual(event.source.segment_id, "S001")

    def test_valid_events_document(self) -> None:
        event = ExtractedEvent(**self._sample_event_kwargs())
        doc = EventsDocument(events=[event])
        self.assertEqual(doc.schema_version, "1.0")
        self.assertEqual(len(doc.events), 1)
        self.assertEqual(doc.events[0].review_status, "pending")

    def test_confidence_bounds(self) -> None:
        for invalid_confidence in (-0.1, 1.01, float("nan"), float("inf")):
            kwargs = self._sample_event_kwargs()
            kwargs["confidence"] = invalid_confidence
            with self.subTest(confidence=invalid_confidence):
                with self.assertRaises(ValidationError):
                    ExtractedEvent(**kwargs)

        for valid_confidence in (0.0, 0.5, 1.0):
            kwargs = self._sample_event_kwargs()
            kwargs["confidence"] = valid_confidence
            event = ExtractedEvent(**kwargs)
            self.assertEqual(event.confidence, valid_confidence)

    def test_extra_fields_forbidden(self) -> None:
        kwargs = self._sample_event_kwargs()
        kwargs["unexpected_field"] = "invalid"
        with self.assertRaises(ValidationError):
            ExtractedEvent(**kwargs)

    def test_source_pointer_time_range_validation(self) -> None:
        with self.assertRaises(ValidationError):
            SourcePointer(
                evidence_id="T001",
                transcript_id="T001",
                segment_id="S001",
                quote="Valid quote",
                start_time=5.0,
                end_time=4.0,
            )

    def test_empty_identifiers_rejected(self) -> None:
        kwargs = self._sample_event_kwargs()
        kwargs["event_id"] = ""
        with self.assertRaises(ValidationError):
            ExtractedEvent(**kwargs)

        kwargs = self._sample_event_kwargs()
        kwargs["event_type"] = ""
        with self.assertRaises(ValidationError):
            ExtractedEvent(**kwargs)

        with self.assertRaises(ValidationError):
            SourcePointer(evidence_id="", quote="Valid quote")

    def test_iso_event_date_parsing(self) -> None:
        kwargs = self._sample_event_kwargs()
        kwargs["event_date"] = "2025-12-15T18:00:00"
        kwargs["date_precision"] = "exact"
        event = ExtractedEvent(**kwargs)
        self.assertIsNotNone(event.event_date)
        self.assertEqual(event.event_date.year, 2025)
        self.assertEqual(event.event_date.month, 12)
        self.assertEqual(event.event_date.day, 15)

    def test_events_json_schema_matches_pydantic_model(self) -> None:
        self.assertTrue(EVENTS_SCHEMA_PATH.is_file())
        schema_on_disk = json.loads(EVENTS_SCHEMA_PATH.read_text(encoding="utf-8"))
        self.assertEqual(
            schema_on_disk.get("$schema"),
            "https://json-schema.org/draft/2020-12/schema",
        )

        generated = EventsDocument.model_json_schema()
        comparable_disk = {
            k: v
            for k, v in schema_on_disk.items()
            if k not in {"$schema", "description"}
        }
        comparable_generated = {
            k: v
            for k, v in generated.items()
            if k != "description"
        }
        self.assertEqual(comparable_disk, comparable_generated)


if __name__ == "__main__":
    unittest.main()
