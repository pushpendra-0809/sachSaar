import copy
import json

import pytest

from modules.extraction.event_extraction import extract_events, extract_segments
from modules.transcription.adapter import (
    TranscriptReviewError,
    to_extraction_format,
)


@pytest.fixture
def reviewed_transcript():
    return {
        "evidence_id": "EV_TEST_001",
        "segments": [
            {
                "segment_id": "SEG_001",
                "start": 1.5,
                "end": 4.2,
                "raw_text": "नमस्ते",
                "display_text": "नमस्ते",
                "review_status": "reviewed",
            },
            {
                "segment_id": "SEG_002",
                "start": 4.2,
                "end": 7.8,
                "raw_text": "Hello",
                "display_text": "Hello",
                "review_status": "reviewed",
            },
        ],
    }


def test_reviewed_transcript_converts_successfully(reviewed_transcript):
    result = to_extraction_format(reviewed_transcript)

    transcript = result["transcripts"][0]

    assert result["schema_version"] == "1.0"
    assert transcript["evidence_id"] == "EV_TEST_001"
    assert transcript["transcript_id"] == "T_EV_TEST_001"
    assert len(transcript["segments"]) == 2
    assert transcript["segments"][0]["text"] == "नमस्ते"


def test_pending_segment_is_rejected(reviewed_transcript):
    reviewed_transcript["segments"][0]["review_status"] = "pending"

    with pytest.raises(TranscriptReviewError):
        to_extraction_format(reviewed_transcript)


def test_missing_reviewed_text_is_rejected(reviewed_transcript):
    reviewed_transcript["segments"][0]["display_text"] = None

    with pytest.raises(TranscriptReviewError):
        to_extraction_format(reviewed_transcript)


def test_evidence_id_and_timestamps_are_preserved(reviewed_transcript):
    result = to_extraction_format(reviewed_transcript)

    transcript = result["transcripts"][0]
    segment = transcript["segments"][0]

    assert transcript["evidence_id"] == "EV_TEST_001"
    assert segment["segment_id"] == "SEG_001"
    assert segment["start_time"] == 1.5
    assert segment["end_time"] == 4.2


def test_whitespace_only_reviewed_text_is_rejected(reviewed_transcript):
    reviewed_transcript["segments"][0]["display_text"] = "   \t\n "

    with pytest.raises(TranscriptReviewError):
        to_extraction_format(reviewed_transcript)


def test_missing_evidence_id_is_rejected(reviewed_transcript):
    reviewed_transcript["evidence_id"] = "   "

    with pytest.raises(ValueError, match="evidence_id"):
        to_extraction_format(reviewed_transcript)


def test_duplicate_segment_id_is_rejected(reviewed_transcript):
    reviewed_transcript["segments"][1]["segment_id"] = "SEG_001"

    with pytest.raises(ValueError, match="Duplicate segment_id"):
        to_extraction_format(reviewed_transcript)


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (-0.5, 2.0),
        (5.0, 4.0),
        (None, 4.0),
        (1.0, None),
        (float("nan"), 4.0),
        (0.0, float("inf")),
        (True, 4.0),
        ("1.5", 4.0),
    ],
)
def test_invalid_or_reversed_timestamps_are_rejected(reviewed_transcript, start, end):
    reviewed_transcript["segments"][0]["start"] = start
    reviewed_transcript["segments"][0]["end"] = end

    with pytest.raises(ValueError):
        to_extraction_format(reviewed_transcript)


@pytest.mark.parametrize("bad_segment_id", [None, "", "   ", 123])
def test_missing_or_invalid_segment_id_is_rejected(reviewed_transcript, bad_segment_id):
    reviewed_transcript["segments"][0]["segment_id"] = bad_segment_id

    with pytest.raises(ValueError, match="segment_id"):
        to_extraction_format(reviewed_transcript)


def test_only_reviewed_display_text_is_passed_to_extraction(reviewed_transcript):
    reviewed_transcript["segments"][0]["raw_text"] = "UNREVIEWED_ASR_RAW_TEXT"
    reviewed_transcript["segments"][0]["display_text"] = "Reviewed Hinglish text"

    result = to_extraction_format(reviewed_transcript)
    seg = result["transcripts"][0]["segments"][0]

    assert seg["text"] == "Reviewed Hinglish text"
    assert "UNREVIEWED_ASR_RAW_TEXT" not in json.dumps(result, ensure_ascii=False)


def test_adapter_does_not_mutate_input_transcript(reviewed_transcript):
    snapshot = copy.deepcopy(reviewed_transcript)
    to_extraction_format(reviewed_transcript)
    assert reviewed_transcript == snapshot


def test_adapter_output_integrates_with_extraction_module(reviewed_transcript):
    reviewed_transcript["segments"][0]["display_text"] = (
        "Flight 26 December ko Delhi se Bengaluru ke liye hai."
    )
    adapted = to_extraction_format(reviewed_transcript)

    normalized = extract_segments(adapted)
    assert len(normalized) == 2
    assert normalized[0] == {
        "evidence_id": "EV_TEST_001",
        "transcript_id": "T_EV_TEST_001",
        "segment_id": "SEG_001",
        "text": "Flight 26 December ko Delhi se Bengaluru ke liye hai.",
        "start_time": 1.5,
        "end_time": 4.2,
    }

    def mock_llm_call(_prompt: str) -> str:
        return json.dumps(
            {
                "schema_version": "1.0",
                "events": [
                    {
                        "event_id": "TEMP-1",
                        "event_type": "travel",
                        "description": "Flight scheduled from Delhi to Bengaluru on 26 December.",
                        "actors": [],
                        "location": "Delhi",
                        "event_date": None,
                        "date_precision": "approximate",
                        "confidence": 0.9,
                        "source": {
                            "evidence_id": "EV_TEST_001",
                            "transcript_id": "T_EV_TEST_001",
                            "segment_id": "SEG_001",
                            "quote": "Flight 26 December ko Delhi se Bengaluru ke liye hai.",
                            "start_time": 1.5,
                            "end_time": 4.2,
                        },
                        "review_status": "pending",
                    }
                ],
            },
            ensure_ascii=False,
        )

    events_doc = extract_events(adapted, mock_llm_call)
    assert len(events_doc.events) == 1
    event = events_doc.events[0]
    assert event.review_status == "pending"
    assert event.source.evidence_id == "EV_TEST_001"
    assert event.source.transcript_id == "T_EV_TEST_001"
    assert event.source.segment_id == "SEG_001"
    assert event.source.start_time == 1.5
    assert event.source.end_time == 4.2
