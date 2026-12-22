"""Adapter for passing reviewed transcripts to event extraction."""

from __future__ import annotations

import math
from typing import Any


class TranscriptReviewError(ValueError):
    """Raised when a transcript contains unreviewed segments."""


def _validate_timestamp(value: Any, *, field_name: str, segment_id: str) -> float:
    """Validate that a segment timestamp is a finite non-negative number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(
            f"Segment {segment_id} has invalid '{field_name}' timestamp: {value!r}"
        )
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0:
        raise ValueError(
            f"Segment {segment_id} has invalid '{field_name}' timestamp: {value!r}"
        )
    return numeric


def to_extraction_format(transcript_data: dict[str, Any]) -> dict[str, Any]:
    """
    Convert reviewed transcription output into the extraction module's
    expected input format.

    Only human-reviewed display_text is passed downstream.
    Original transcription data remains unchanged.
    """
    if not isinstance(transcript_data, dict):
        raise ValueError("Transcript data must be a dictionary.")

    evidence_id = transcript_data.get("evidence_id")

    if not isinstance(evidence_id, str) or not evidence_id.strip():
        raise ValueError("Transcript is missing evidence_id.")

    evidence_id = evidence_id.strip()

    source_segments = transcript_data.get("segments")

    if not isinstance(source_segments, list):
        raise ValueError("Transcript segments must be a list.")

    converted_segments: list[dict[str, Any]] = []
    seen_segment_ids: set[str] = set()

    for idx, segment in enumerate(source_segments):
        if not isinstance(segment, dict):
            raise ValueError(f"Segment at index {idx} must be a dictionary.")

        segment_id = segment.get("segment_id")
        if not isinstance(segment_id, str) or not segment_id.strip():
            raise ValueError(f"Segment at index {idx} is missing a valid segment_id.")
        segment_id = segment_id.strip()

        if segment_id in seen_segment_ids:
            raise ValueError(f"Duplicate segment_id found in transcript: {segment_id}")
        seen_segment_ids.add(segment_id)

        if segment.get("review_status") != "reviewed":
            raise TranscriptReviewError(
                f"Segment {segment_id} is not reviewed."
            )

        display_text = segment.get("display_text")

        if not isinstance(display_text, str) or not display_text.strip():
            raise TranscriptReviewError(
                f"Segment {segment_id} has no reviewed text."
            )

        start_time = _validate_timestamp(
            segment.get("start"),
            field_name="start",
            segment_id=segment_id,
        )
        end_time = _validate_timestamp(
            segment.get("end"),
            field_name="end",
            segment_id=segment_id,
        )
        if end_time < start_time:
            raise ValueError(
                f"Segment {segment_id} has end ({end_time}) earlier than start ({start_time})."
            )

        converted_segments.append({
            "segment_id": segment_id,
            "text": display_text.strip(),
            "start_time": start_time,
            "end_time": end_time,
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
