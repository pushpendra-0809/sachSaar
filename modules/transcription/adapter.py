
"""Adapter for passing reviewed transcripts to event extraction."""

from __future__ import annotations

from typing import Any


class TranscriptReviewError(ValueError):
    """Raised when a transcript contains unreviewed segments."""


def to_extraction_format(transcript_data: dict[str, Any]) -> dict[str, Any]:
    """
    Convert reviewed transcription output into the extraction module's
    expected input format.

    Only human-reviewed display_text is passed downstream.
    Original transcription data remains unchanged.
    """

    evidence_id = transcript_data.get("evidence_id")

    if not evidence_id:
        raise ValueError("Transcript is missing evidence_id.")

    source_segments = transcript_data.get("segments")

    if not isinstance(source_segments, list):
        raise ValueError("Transcript segments must be a list.")

    converted_segments = []

    for segment in source_segments:

        if segment.get("review_status") != "reviewed":
            raise TranscriptReviewError(
                f"Segment {segment.get('segment_id')} is not reviewed."
            )

        display_text = segment.get("display_text")

        if not isinstance(display_text, str) or not display_text.strip():
            raise TranscriptReviewError(
                f"Segment {segment.get('segment_id')} has no reviewed text."
            )

        converted_segments.append({
            "segment_id": segment["segment_id"],
            "text": display_text.strip(),
            "start_time": segment["start"],
            "end_time": segment["end"],
        })

    return {
        "schema_version": "1.0",
        "transcripts": [
            {
                "transcript_id": f"T_{evidence_id}",
                "evidence_id": evidence_id,
                "segments": converted_segments,
            }
        ],
    }
