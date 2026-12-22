"""Tests for transcript loading and segment normalization."""

import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from modules.extraction.event_extraction import (
    DEFAULT_TRANSCRIPT_PATH,
    extract_segments,
    load_transcripts,
)


class TestTranscriptInput(unittest.TestCase):
    def test_default_synthetic_transcript_exists(self) -> None:
        self.assertTrue(DEFAULT_TRANSCRIPT_PATH.is_file())
        self.assertEqual(
            DEFAULT_TRANSCRIPT_PATH,
            PROJECT_ROOT / "data" / "synthetic_cases" / "sample_transcript.json",
        )

    def test_load_and_extract_segments(self) -> None:
        data = load_transcripts(DEFAULT_TRANSCRIPT_PATH)
        segments = extract_segments(data)

        self.assertEqual(len(segments), 2)
        self.assertEqual(segments[0]["transcript_id"], "T001")
        self.assertEqual(segments[0]["evidence_id"], "T001")
        self.assertEqual(segments[0]["segment_id"], "S001")
        self.assertEqual(
            segments[0]["text"],
            "Main 15 December ko shaam 6 baje market gaya tha.",
        )
        self.assertEqual(segments[0]["start_time"], 0.0)
        self.assertEqual(segments[0]["end_time"], 4.5)

        self.assertEqual(segments[1]["segment_id"], "S002")
        self.assertEqual(segments[1]["start_time"], 4.5)
        self.assertEqual(segments[1]["end_time"], 8.0)

    def test_load_transcripts_uses_default_path(self) -> None:
        data = load_transcripts()
        self.assertEqual(data["schema_version"], "1.0")
        self.assertEqual(len(data["transcripts"]), 1)

    def test_explicit_evidence_id_preserved(self) -> None:
        payload = {
            "schema_version": "1.0",
            "transcripts": [
                {
                    "transcript_id": "T002",
                    "evidence_id": "EV-100",
                    "segments": [
                        {
                            "segment_id": "S001",
                            "text": "Kal subah meeting hui.",
                            "start_time": 0.0,
                            "end_time": 2.0,
                        },
                        {
                            "segment_id": "S002",
                            "evidence_id": "EV-100-SEG2",
                            "text": "Uske baad report bheji.",
                            "start_time": 2.0,
                            "end_time": 4.0,
                        },
                    ],
                }
            ],
        }
        segments = extract_segments(payload)
        self.assertEqual(segments[0]["evidence_id"], "EV-100")
        self.assertEqual(segments[1]["evidence_id"], "EV-100-SEG2")

    def test_missing_file_raises_file_not_found(self) -> None:
        missing = PROJECT_ROOT / "data" / "synthetic_cases" / "does_not_exist.json"
        with self.assertRaises(FileNotFoundError):
            load_transcripts(missing)

    def test_missing_transcripts_key_raises_value_error(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            extract_segments({"schema_version": "1.0"})
        self.assertIn("transcripts", str(ctx.exception))

    def test_empty_transcripts_list_returns_empty_list(self) -> None:
        self.assertEqual(
            extract_segments({"schema_version": "1.0", "transcripts": []}),
            [],
        )

    def test_invalid_transcript_structure_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            extract_segments({"transcripts": "not-a-list"})

        with self.assertRaises(ValueError):
            extract_segments({"transcripts": [{"segments": []}]})

        with self.assertRaises(ValueError):
            extract_segments(
                {
                    "transcripts": [
                        {
                            "transcript_id": "T001",
                            "segments": [
                                {"segment_id": "S001", "text": "One"},
                                {"segment_id": "S001", "text": "Duplicate"},
                            ],
                        }
                    ]
                }
            )


if __name__ == "__main__":
    unittest.main()
