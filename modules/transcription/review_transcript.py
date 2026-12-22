"""Human review utilities and CLI for Hindi/Hinglish transcripts."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parents[2]

TRANSCRIPT_FILE = (
    BASE_DIR / "data" / "synthetic_cases" / "transcript_sample_2_new.json"
)


def load_transcript(transcript_path: str | Path = TRANSCRIPT_FILE) -> dict[str, Any]:
    """Load a transcript JSON file from disk."""
    path = Path(transcript_path)
    with path.open("r", encoding="utf-8") as file:
        return json.load(file)


def save_transcript(
    data: dict[str, Any],
    transcript_path: str | Path = TRANSCRIPT_FILE,
) -> Path:
    """Atomically save a transcript JSON file to disk."""
    path = Path(transcript_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            json.dump(data, handle, ensure_ascii=False, indent=4)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink()
        raise
    return path


def apply_segment_review(
    transcript_data: dict[str, Any],
    segment_id: str,
    display_text: str,
) -> dict[str, Any]:
    """Record a human-reviewed ``display_text`` for ``segment_id``.

    Preserves ``raw_text`` unmodified and marks ``review_status`` as ``reviewed``.
    """
    if not isinstance(display_text, str) or not display_text.strip():
        raise ValueError("Reviewed display_text must be a non-empty string.")

    segments = transcript_data.get("segments")
    if not isinstance(segments, list):
        raise ValueError("Transcript data must contain a 'segments' list.")

    for segment in segments:
        if segment.get("segment_id") == segment_id:
            segment["display_text"] = display_text.strip()
            segment["review_status"] = "reviewed"
            return segment

    raise KeyError(f"Segment '{segment_id}' not found in transcript.")


def review_segments(
    transcript_path: str | Path = TRANSCRIPT_FILE,
) -> dict[str, Any]:
    """Interactively review pending transcript segments in the terminal."""
    path = Path(transcript_path)
    data = load_transcript(path)

    print("\n===== SACHSAAR TRANSCRIPT REVIEW =====")
    print(f"File: {path}")
    print("Hindi: Devanagari | English: Roman script")
    print("\nCommands:")
    print("  Enter = Skip segment")
    print("  a     = Accept original raw_text as reviewed text")
    print("  q     = Quit review")
    print("  Type correction = Save reviewed text\n")

    pending_segments = [
        segment for segment in data["segments"]
        if segment.get("review_status") != "reviewed"
    ]

    if not pending_segments:
        print("All segments have been reviewed!")
        return data

    print(f"Pending segments: {len(pending_segments)}")

    for segment in pending_segments:
        print("\n" + "-" * 55)
        print(f"Segment: {segment['segment_id']}")
        print(f"Timestamp: {segment['start']} - {segment['end']} sec")
        print(f"Original: {segment['raw_text']}")

        correction = input("\nEnter Hinglish correction: ").strip()

        if correction.lower() == "q":
            print("\nReview stopped. All previous corrections are saved.")
            break

        if correction == "":
            print("Skipped. Segment remains pending.")
            continue

        reviewed_text = (
            segment["raw_text"]
            if correction.lower() == "a"
            else correction
        )

        apply_segment_review(data, segment["segment_id"], reviewed_text)
        save_transcript(data, path)
        print("Correction saved!")

    reviewed_count = sum(
        1 for segment in data["segments"]
        if segment.get("review_status") == "reviewed"
    )

    print("\n===== REVIEW SUMMARY =====")
    print(f"Total segments: {len(data['segments'])}")
    print(f"Reviewed: {reviewed_count}")
    print(f"Pending: {len(data['segments']) - reviewed_count}")

    return data


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Interactively review pending SachSaar transcript segments."
    )
    parser.add_argument(
        "--file",
        type=Path,
        default=TRANSCRIPT_FILE,
        help=f"Path to transcript JSON file (default: {TRANSCRIPT_FILE}).",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = _parse_args()
    review_segments(args.file)
