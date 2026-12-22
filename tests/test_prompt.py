"""Tests for extraction prompt loading and rendering."""

import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from modules.extraction.event_extraction import (
    PROMPT_PATH,
    TRANSCRIPT_PLACEHOLDER,
    build_prompt,
    extract_segments,
    load_prompt,
    load_transcripts,
)


class TestExtractionPrompt(unittest.TestCase):
    def test_prompt_file_loads_and_contains_rules(self) -> None:
        self.assertTrue(PROMPT_PATH.is_file())
        prompt = load_prompt()
        self.assertGreater(len(prompt), 100)
        self.assertIn(TRANSCRIPT_PLACEHOLDER, prompt)

        for required_term in (
            "evidence_id",
            "transcript_id",
            "segment_id",
            "review_status",
            "pending",
            "exact",
            "approximate",
            "relative",
            "unknown",
            "Hindi",
            "Hinglish",
            "English",
        ):
            with self.subTest(term=required_term):
                self.assertIn(required_term, prompt)

    def test_build_prompt_injects_segments(self) -> None:
        segments = extract_segments(load_transcripts())
        rendered = build_prompt(segments)

        self.assertNotIn(TRANSCRIPT_PLACEHOLDER, rendered)
        self.assertIn("T001", rendered)
        self.assertIn("S001", rendered)
        self.assertIn("Main 15 December ko shaam 6 baje market gaya tha.", rendered)

    def test_build_prompt_rejects_missing_placeholder(self) -> None:
        with self.assertRaises(ValueError):
            build_prompt([], prompt_template="No placeholder here.")


if __name__ == "__main__":
    unittest.main()
