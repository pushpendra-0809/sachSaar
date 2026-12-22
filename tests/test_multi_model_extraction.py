"""Mocked unit tests for configurable multi-model extraction (Ollama + Gemini)."""

from __future__ import annotations

import json
import unittest
import urllib.error
from io import BytesIO
from unittest import mock

from modules.extraction.multi_model import (
    CONFIDENCE_NOTE,
    cross_check_events,
    extract_events_with_provider,
    extract_explicit_amount,
    run_configured_extraction,
)
from modules.extraction.providers import (
    GeminiProvider,
    OfflineModeError,
    OllamaProvider,
    ProviderError,
    get_extraction_provider,
)
from ui.screens.components import model_provenance_badge

SAMPLE_TRANSCRIPT = {
    "schema_version": "1.0",
    "transcripts": [
        {
            "transcript_id": "T001",
            "evidence_id": "EV-SYNTH-001",
            "segments": [
                {
                    "segment_id": "S001",
                    "text": "Maine Rahul ko 5000 bhej diye.",
                    "start_time": 0.0,
                    "end_time": 3.5,
                }
            ],
        }
    ],
}


def _event_payload(
    *,
    event_type: str = "payment",
    description: str = "Sent 5000 to Rahul",
    actors: list[str] | None = None,
    location: str | None = None,
    confidence: float = 0.85,
    quote: str = "5000 bhej diye",
    evidence_id: str = "EV-SYNTH-001",
    segment_id: str = "S001",
    start_time: float = 0.0,
    end_time: float = 3.5,
    event_date: str | None = None,
) -> str:
    return json.dumps(
        {
            "schema_version": "1.0",
            "events": [
                {
                    "event_id": "tmp",
                    "event_type": event_type,
                    "description": description,
                    "actors": actors if actors is not None else ["Speaker", "Rahul"],
                    "location": location,
                    "event_date": event_date,
                    "date_precision": "exact" if event_date else "unknown",
                    "confidence": confidence,
                    "source": {
                        "evidence_id": evidence_id,
                        "transcript_id": "T001",
                        "segment_id": segment_id,
                        "quote": quote,
                        "start_time": start_time,
                        "end_time": end_time,
                    },
                    "review_status": "pending",
                }
            ],
        }
    )


class _StubProvider:
    def __init__(self, provider_name: str, model_name: str, response: str) -> None:
        self.provider_name = provider_name
        self.model_name = model_name
        self._response = response

    def generate(self, prompt: str) -> str:
        return self._response


class TestProviders(unittest.TestCase):
    def test_ollama_provider_success_and_qwen_model(self) -> None:
        provider = OllamaProvider(model_name="qwen2.5:3b", base_url="http://localhost:11434")
        fake_resp = BytesIO(json.dumps({"response": _event_payload()}).encode("utf-8"))
        fake_resp.__enter__ = lambda s: s
        fake_resp.__exit__ = lambda *a: None

        with mock.patch("urllib.request.urlopen", return_value=fake_resp):
            result = extract_events_with_provider(SAMPLE_TRANSCRIPT, provider)

        self.assertEqual(len(result.document.events), 1)
        self.assertEqual(result.records[0].provider, "ollama")
        self.assertEqual(result.records[0].model_name, "qwen2.5:3b")
        self.assertEqual(result.document.events[0].review_status, "pending")

    def test_ollama_connection_failure(self) -> None:
        provider = OllamaProvider(model_name="llama3.2:3b", base_url="http://localhost:11434")
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=urllib.error.URLError("connection refused"),
        ):
            with self.assertRaises(ProviderError):
                provider.generate("test prompt")

    def test_gemini_provider_compatibility(self) -> None:
        with mock.patch.dict(
            "os.environ",
            {"SACHSAAR_OFFLINE": "0", "GEMINI_MODEL": "gemini-test-model"},
            clear=False,
        ):
            provider = get_extraction_provider("gemini", allow_external_synthetic=True)
            with mock.patch(
                "modules.extraction.providers.gemini_generate",
                return_value=_event_payload(),
            ) as mocked:
                result = extract_events_with_provider(SAMPLE_TRANSCRIPT, provider)
            mocked.assert_called_once()
        self.assertEqual(len(result.document.events), 1)
        self.assertEqual(result.records[0].provider, "gemini")

    def test_offline_mode_blocks_gemini_without_network(self) -> None:
        provider = GeminiProvider(model_name="gemini-test-model")
        with mock.patch.dict("os.environ", {"SACHSAAR_OFFLINE": "true"}, clear=False):
            with mock.patch("modules.extraction.providers.gemini_generate") as mocked:
                with self.assertRaises(OfflineModeError):
                    provider.generate("synthetic prompt")
                mocked.assert_not_called()


class TestValidationAndCrossCheck(unittest.TestCase):
    def test_invalid_json_raises(self) -> None:
        bad = _StubProvider("ollama", "llama3.2:3b", "{not-json")
        with self.assertRaises(ValueError):
            extract_events_with_provider(SAMPLE_TRANSCRIPT, bad)

    def test_invalid_source_pointer_drops_event(self) -> None:
        hallucinated = _StubProvider(
            "ollama",
            "llama3.2:3b",
            _event_payload(quote="hallucinated quote not in source"),
        )
        result = extract_events_with_provider(SAMPLE_TRANSCRIPT, hallucinated)
        self.assertEqual(len(result.document.events), 0)
        self.assertEqual(len(result.dropped), 1)
        self.assertIn("verbatim", result.dropped[0]["reason"])

    def test_cross_check_agreement_retains_provenance(self) -> None:
        p1 = _StubProvider("ollama", "llama3.2:3b", _event_payload())
        p2 = _StubProvider("ollama", "qwen2.5:3b", _event_payload())
        result = run_configured_extraction(
            SAMPLE_TRANSCRIPT, primary=p1, secondary=p2, mode="cross_check"
        )
        self.assertEqual(result.mode, "cross_check")
        self.assertEqual(len(result.document.events), 1)
        rec = result.records[0]
        self.assertFalse(rec.needs_review)
        self.assertEqual(rec.model_name, "llama3.2:3b | qwen2.5:3b")
        self.assertEqual(result.document.events[0].review_status, "pending")

    def test_cross_check_disagreement_flags_needs_review_and_preserves_both(self) -> None:
        p1 = _StubProvider(
            "ollama",
            "llama3.2:3b",
            _event_payload(event_type="payment", description="Sent 5000 to Rahul"),
        )
        p2 = _StubProvider(
            "gemini",
            "gemini-test-model",
            _event_payload(event_type="transfer", description="Sent 50000 to Rahul", actors=["Speaker"]),
        )
        result = run_configured_extraction(
            SAMPLE_TRANSCRIPT, primary=p1, secondary=p2, mode="cross_check"
        )
        rec = result.records[0]
        self.assertTrue(rec.needs_review)
        self.assertIn("event_type", rec.disagreement_note or "")
        self.assertIn("amount", rec.disagreement_note or "")
        self.assertIn("entities", rec.disagreement_note or "")
        self.assertEqual(len(rec.alternate_extractions), 1)
        self.assertEqual(rec.alternate_extractions[0]["provider"], "gemini")
        self.assertEqual(result.document.events[0].review_status, "pending")

        html = model_provenance_badge(
            provider=rec.provider,
            model_name=rec.model_name,
            needs_review=rec.needs_review,
            disagreement_note=rec.disagreement_note,
        )
        self.assertIn("Models disagree", html)
        self.assertIn("llama3.2:3b", html)

    def test_cross_check_single_model_only_event_requires_review(self) -> None:
        p1 = _StubProvider("ollama", "llama3.2:3b", _event_payload())
        p2 = _StubProvider("ollama", "qwen2.5:3b", json.dumps({"schema_version": "1.0", "events": []}))
        res1 = extract_events_with_provider(SAMPLE_TRANSCRIPT, p1)
        res2 = extract_events_with_provider(SAMPLE_TRANSCRIPT, p2)
        merged = cross_check_events(res1, res2)
        self.assertTrue(merged.records[0].needs_review)
        self.assertIn("Only extracted by", merged.records[0].disagreement_note or "")


class TestHinglishRegressions(unittest.TestCase):
    HINGLISH_CASE = {
        "schema_version": "1.0",
        "transcripts": [
            {
                "transcript_id": "T_SYNTH_001",
                "evidence_id": "EV-SYNTH-001",
                "segments": [
                    {
                        "segment_id": "SEG_001",
                        "text": "Maine 12 March 2026 ko Rahul ko 5000 rupees bhej diye.",
                        "start_time": 0.0,
                        "end_time": 4.0,
                    }
                ],
            }
        ],
    }

    def test_maine_pronoun_not_location_and_amount_preserved(self) -> None:
        bad_model_output = json.dumps(
            {
                "schema_version": "1.0",
                "events": [
                    {
                        "event_id": "tmp",
                        "event_type": "Transfer",
                        "description": "transfer of money",
                        "actors": ["Rahul", "Unknown"],
                        "location": "Maine",
                        "event_date": "2026-03-12T00:00:00",
                        "date_precision": "exact",
                        "confidence": 1.0,
                        "source": {
                            "evidence_id": "EV-SYNTH-001",
                            "transcript_id": "T_SYNTH_001",
                            "segment_id": "SEG_001",
                            "quote": "Maine 12 March 2026 ko Rahul ko 5000 rupees bhej diye.",
                            "start_time": 0.0,
                            "end_time": 4.0,
                        },
                        "review_status": "pending",
                    }
                ],
            }
        )
        result = extract_events_with_provider(
            self.HINGLISH_CASE,
            _StubProvider("ollama", "llama3.2:3b", bad_model_output),
        )
        ev = result.document.events[0]
        rec = result.records[0]

        self.assertIsNone(ev.location)
        self.assertEqual(rec.amount, 5000)
        self.assertEqual(ev.confidence, 1.0)
        self.assertEqual(rec.confidence_note, CONFIDENCE_NOTE)
        self.assertTrue(rec.needs_review)
        self.assertIn("Maine", rec.disagreement_note or "")
        self.assertIn("5000", rec.disagreement_note or "")
        self.assertEqual(ev.review_status, "pending")

    def test_actual_geographic_location_preserved_and_fabricated_cleared(self) -> None:
        transcript = {
            "schema_version": "1.0",
            "transcripts": [
                {
                    "transcript_id": "T001",
                    "evidence_id": "EV-SYNTH-001",
                    "segments": [
                        {
                            "segment_id": "S001",
                            "text": "Main Delhi mein hoon.",
                            "start_time": 0.0,
                            "end_time": 2.0,
                        }
                    ],
                }
            ],
        }
        good_loc = _StubProvider(
            "ollama",
            "llama3.2:3b",
            _event_payload(
                event_type="location_claim",
                description="Speaker is in Delhi",
                location="Delhi",
                quote="Main Delhi mein hoon.",
                end_time=2.0,
            ),
        )
        res_good = extract_events_with_provider(transcript, good_loc)
        self.assertEqual(res_good.document.events[0].location, "Delhi")
        self.assertIsNone(res_good.records[0].amount)

        bad_loc = _StubProvider(
            "ollama",
            "llama3.2:3b",
            _event_payload(
                event_type="location_claim",
                description="Speaker is in Mumbai",
                location="Mumbai",
                quote="Main Delhi mein hoon.",
                end_time=2.0,
            ),
        )
        res_bad = extract_events_with_provider(transcript, bad_loc)
        self.assertIsNone(res_bad.document.events[0].location)
        self.assertTrue(res_bad.records[0].needs_review)

    def test_missing_amount_never_invented_and_year_ignored(self) -> None:
        self.assertIsNone(extract_explicit_amount("12 March 2026 ko baat hui."))
        self.assertEqual(extract_explicit_amount("₹5,000 bhej diye"), 5000)
        self.assertEqual(extract_explicit_amount("5000 rupees transfer"), 5000)
        self.assertEqual(extract_explicit_amount("pachaas hazaar diye"), 50000)

    def test_conflicting_locations_across_models(self) -> None:
        transcript = {
            "schema_version": "1.0",
            "transcripts": [
                {
                    "transcript_id": "T001",
                    "evidence_id": "EV-SYNTH-001",
                    "segments": [
                        {
                            "segment_id": "S001",
                            "text": "Main Delhi ya Pune mein hoon.",
                            "start_time": 0.0,
                            "end_time": 2.5,
                        }
                    ],
                }
            ],
        }
        p1 = _StubProvider(
            "ollama",
            "llama3.2:3b",
            _event_payload(
                event_type="location_claim",
                description="Speaker in Delhi",
                location="Delhi",
                quote="Main Delhi ya Pune mein hoon.",
                end_time=2.5,
            ),
        )
        p2 = _StubProvider(
            "ollama",
            "qwen2.5:3b",
            _event_payload(
                event_type="location_claim",
                description="Speaker in Pune",
                location="Pune",
                quote="Main Delhi ya Pune mein hoon.",
                end_time=2.5,
            ),
        )
        merged = run_configured_extraction(transcript, primary=p1, secondary=p2, mode="cross_check")
        rec = merged.records[0]
        self.assertTrue(rec.needs_review)
        self.assertIn("location", rec.disagreement_note or "")
        self.assertEqual(rec.alternate_extractions[0]["event"]["location"], "Pune")
        self.assertEqual(merged.document.events[0].review_status, "pending")

    def test_duplicate_events_in_same_segment_matched_one_to_one(self) -> None:
        def _two_events(second_type: str) -> str:
            return json.dumps(
                {
                    "schema_version": "1.0",
                    "events": [
                        {
                            "event_id": "a",
                            "event_type": "payment",
                            "description": "Sent 5000 rupees to Rahul",
                            "actors": ["Speaker", "Rahul"],
                            "location": None,
                            "event_date": None,
                            "date_precision": "unknown",
                            "confidence": 0.8,
                            "source": {
                                "evidence_id": "EV-SYNTH-001",
                                "transcript_id": "T001",
                                "segment_id": "S001",
                                "quote": "5000 bhej diye",
                                "start_time": 0.0,
                                "end_time": 3.5,
                            },
                            "review_status": "pending",
                        },
                        {
                            "event_id": "b",
                            "event_type": second_type,
                            "description": "Called Rahul",
                            "actors": ["Speaker", "Rahul"],
                            "location": None,
                            "event_date": None,
                            "date_precision": "unknown",
                            "confidence": 0.8,
                            "source": {
                                "evidence_id": "EV-SYNTH-001",
                                "transcript_id": "T001",
                                "segment_id": "S001",
                                "quote": "5000 bhej diye",
                                "start_time": 0.0,
                                "end_time": 3.5,
                            },
                            "review_status": "pending",
                        },
                    ],
                }
            )

        p1 = _StubProvider("ollama", "llama3.2:3b", _two_events("call"))
        p2 = _StubProvider("ollama", "qwen2.5:3b", _two_events("call"))
        merged = run_configured_extraction(SAMPLE_TRANSCRIPT, primary=p1, secondary=p2, mode="cross_check")
        self.assertEqual(len(merged.document.events), 2)
        self.assertTrue(all(not r.needs_review for r in merged.records))
        self.assertTrue(all(e.review_status == "pending" for e in merged.document.events))

    def test_unrelated_segments_with_close_timestamps_never_matched(self) -> None:
        two_segs = {
            "schema_version": "1.0",
            "transcripts": [
                {
                    "transcript_id": "T001",
                    "evidence_id": "EV-SYNTH-001",
                    "segments": [
                        {"segment_id": "S001", "text": "5000 rupees sent", "start_time": 0.0, "end_time": 2.0},
                        {"segment_id": "S002", "text": "5000 rupees sent", "start_time": 2.1, "end_time": 4.0},
                    ],
                }
            ],
        }
        p1 = _StubProvider(
            "ollama",
            "llama3.2:3b",
            _event_payload(
                description="Sent 5000 rupees",
                quote="5000 rupees sent",
                segment_id="S001",
                start_time=0.0,
                end_time=2.0,
            ),
        )
        p2 = _StubProvider(
            "ollama",
            "qwen2.5:3b",
            _event_payload(
                description="Sent 5000 rupees",
                quote="5000 rupees sent",
                segment_id="S002",
                start_time=2.1,
                end_time=4.0,
            ),
        )
        merged = run_configured_extraction(two_segs, primary=p1, secondary=p2, mode="cross_check")
        self.assertEqual(len(merged.document.events), 2)
        self.assertTrue(all(r.needs_review for r in merged.records))
        self.assertTrue(all(e.review_status == "pending" for e in merged.document.events))


if __name__ == "__main__":
    unittest.main()
