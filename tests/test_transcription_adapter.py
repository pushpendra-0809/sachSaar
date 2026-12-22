import pytest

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
