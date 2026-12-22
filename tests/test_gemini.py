"""Unit tests for Gemini client and extract_events_with_gemini (mocked, no live API calls)."""

import json
import os
import sys
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from pydantic import ValidationError

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from modules.extraction import event_extraction, gemini_client
from modules.extraction.event_models import EventsDocument
from modules.extraction.gemini_client import (
    GeminiAPIError,
    gemini_generate,
    get_gemini_api_key,
    get_gemini_model,
)

FAKE_API_KEY = "AIzaSyTEST_FAKE_KEY_DO_NOT_USE_123456"
FAKE_MODEL = "gemini-test-model"


def _make_fake_genai_modules(generate_side_effect=None, return_text=None):
    """Build lightweight fake google.genai and types objects for testing."""
    fake_client = MagicMock()
    if generate_side_effect is not None:
        fake_client.models.generate_content.side_effect = generate_side_effect
    else:
        fake_client.models.generate_content.return_value = SimpleNamespace(
            text=return_text
        )

    fake_genai = MagicMock()
    fake_genai.Client.return_value = fake_client

    fake_types = SimpleNamespace(
        GenerateContentConfig=lambda **kwargs: SimpleNamespace(**kwargs)
    )
    return fake_genai, fake_types, fake_client


def _valid_response_json(event_override: dict | None = None) -> str:
    event = {
        "event_id": "LLM-ID",
        "event_type": "travel",
        "description": "Speaker went to the market in the evening.",
        "actors": ["Speaker"],
        "location": "Market",
        "event_date": None,
        "date_precision": "relative",
        "confidence": 0.92,
        "source": {
            "evidence_id": "T001",
            "transcript_id": "T001",
            "segment_id": "S001",
            "quote": "Main 15 December ko shaam 6 baje market gaya tha.",
            "start_time": 0.0,
            "end_time": 4.5,
        },
        "review_status": "approved",
    }
    if event_override:
        event.update(event_override)
    return json.dumps({"schema_version": "1.0", "events": [event]}, ensure_ascii=False)


class TestGeminiConfiguration(unittest.TestCase):
    def test_missing_api_key_raises_value_error(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ValueError) as ctx:
                get_gemini_api_key()
            self.assertIn("GEMINI_API_KEY", str(ctx.exception))

    def test_missing_model_raises_value_error(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ValueError) as ctx:
                get_gemini_model()
            self.assertIn("GEMINI_MODEL", str(ctx.exception))

    def test_invalid_model_with_whitespace_raises_value_error(self) -> None:
        with patch.dict(os.environ, {"GEMINI_MODEL": "invalid model name"}, clear=True):
            with self.assertRaises(ValueError):
                get_gemini_model()

    def test_explicit_model_overrides_env_var(self) -> None:
        with patch.dict(os.environ, {"GEMINI_MODEL": "env-model"}, clear=True):
            self.assertEqual(get_gemini_model("override-model"), "override-model")


class TestGeminiClientAndPipeline(unittest.TestCase):
    def setUp(self) -> None:
        self.transcript_data = event_extraction.load_transcripts()
        self.env = {
            "GEMINI_API_KEY": FAKE_API_KEY,
            "GEMINI_MODEL": FAKE_MODEL,
        }

    def test_gemini_generate_mocked_sdk_call(self) -> None:
        raw_json = _valid_response_json()
        fake_genai, fake_types, fake_client = _make_fake_genai_modules(
            return_text=raw_json
        )

        with patch.dict(os.environ, self.env, clear=True):
            with patch.object(
                gemini_client,
                "_import_genai",
                return_value=(fake_genai, fake_types),
            ):
                result = gemini_generate("Extract events from synthetic data.")

        self.assertEqual(result, raw_json)
        fake_genai.Client.assert_called_once_with(api_key=FAKE_API_KEY)
        call_kwargs = fake_client.models.generate_content.call_args.kwargs
        self.assertEqual(call_kwargs["model"], FAKE_MODEL)
        self.assertEqual(call_kwargs["contents"], "Extract events from synthetic data.")
        self.assertEqual(call_kwargs["config"].response_mime_type, "application/json")
        self.assertEqual(
            call_kwargs["config"].response_json_schema,
            EventsDocument.model_json_schema(),
        )
        self.assertFalse(hasattr(call_kwargs["config"], "response_schema"))

    def test_gemini_generate_empty_prompt_rejected(self) -> None:
        with patch.dict(os.environ, self.env, clear=True):
            with self.assertRaises(ValueError):
                gemini_generate("   ")

    def test_gemini_generate_empty_response_raises_value_error(self) -> None:
        for empty_text in (None, "", "   "):
            fake_genai, fake_types, _ = _make_fake_genai_modules(
                return_text=empty_text
            )
            with self.subTest(empty_text=empty_text):
                with patch.dict(os.environ, self.env, clear=True):
                    with patch.object(
                        gemini_client,
                        "_import_genai",
                        return_value=(fake_genai, fake_types),
                    ):
                        with self.assertRaises(ValueError):
                            gemini_generate("Valid prompt")

    def test_gemini_generate_api_errors_are_classified_and_redacted(self) -> None:
        class FakeStatusError(Exception):
            def __init__(self, message: str, code: int) -> None:
                super().__init__(message)
                self.code = code

        cases = [
            (FakeStatusError(f"Unauthorized key {FAKE_API_KEY}", 401), "authentication"),
            (FakeStatusError("Rate limit exceeded", 429), "rate limit"),
            (FakeStatusError("Model not found", 404), "model"),
            (ConnectionError("Network unreachable"), "network"),
        ]
        for exc, expected_word in cases:
            fake_genai, fake_types, _ = _make_fake_genai_modules(
                generate_side_effect=exc
            )
            with self.subTest(expected_word=expected_word):
                with patch.dict(os.environ, self.env, clear=True):
                    with patch.object(
                        gemini_client,
                        "_import_genai",
                        return_value=(fake_genai, fake_types),
                    ):
                        with self.assertRaises(GeminiAPIError) as ctx:
                            gemini_generate("Valid prompt")
                message = str(ctx.exception)
                self.assertIn(expected_word, message.lower())
                self.assertNotIn(FAKE_API_KEY, message)

    def test_extract_events_with_gemini_full_pipeline(self) -> None:
        raw_json = _valid_response_json()
        with patch.object(
            event_extraction,
            "gemini_generate",
            return_value=raw_json,
        ) as mocked_gemini:
            doc = event_extraction.extract_events_with_gemini(
                self.transcript_data,
                model=FAKE_MODEL,
            )

        mocked_gemini.assert_called_once()
        prompt_sent = mocked_gemini.call_args.args[0]
        self.assertNotIn("{transcript_segments}", prompt_sent)
        self.assertIn("T001", prompt_sent)
        self.assertEqual(mocked_gemini.call_args.kwargs["model"], FAKE_MODEL)

        self.assertIsInstance(doc, EventsDocument)
        self.assertEqual(len(doc.events), 1)
        event = doc.events[0]
        self.assertEqual(event.review_status, "pending")
        self.assertEqual(str(uuid.UUID(event.event_id, version=4)), event.event_id)
        self.assertEqual(event.source.segment_id, "S001")
        self.assertEqual(event.source.evidence_id, "T001")

    def test_extract_events_with_gemini_propagates_validation_and_pointer_errors(self) -> None:
        # Malformed JSON
        with patch.object(event_extraction, "gemini_generate", return_value="not json"):
            with self.assertRaises(ValueError):
                event_extraction.extract_events_with_gemini(self.transcript_data)

        # Pydantic validation failure
        bad_conf = _valid_response_json({"confidence": 1.8})
        with patch.object(event_extraction, "gemini_generate", return_value=bad_conf):
            with self.assertRaises(ValidationError):
                event_extraction.extract_events_with_gemini(self.transcript_data)

        # Source pointer mismatch
        bad_pointer = _valid_response_json(
            {
                "source": {
                    "evidence_id": "T001",
                    "transcript_id": "T001",
                    "segment_id": "S001",
                    "quote": "Fabricated quote not in transcript.",
                    "start_time": 0.0,
                    "end_time": 4.5,
                }
            }
        )
        with patch.object(event_extraction, "gemini_generate", return_value=bad_pointer):
            with self.assertRaises(ValueError):
                event_extraction.extract_events_with_gemini(self.transcript_data)

    def test_empty_transcript_does_not_call_gemini(self) -> None:
        with patch.object(event_extraction, "gemini_generate") as mocked_gemini:
            doc = event_extraction.extract_events_with_gemini(
                {"schema_version": "1.0", "transcripts": []}
            )
        mocked_gemini.assert_not_called()
        self.assertEqual(doc.events, [])


if __name__ == "__main__":
    unittest.main()
