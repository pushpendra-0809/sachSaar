"""
Optional live smoke test for Gemini event extraction.

Not discovered by standard unittest runs (filename does not start with test_).
Uses ONLY the synthetic transcript at data/synthetic_cases/sample_transcript.json
and runs ONLY when GEMINI_API_KEY and GEMINI_MODEL are configured.

Usage:
    python tests/smoke_gemini_live.py
"""

import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from modules.extraction.event_extraction import (
    DEFAULT_TRANSCRIPT_PATH,
    extract_events_with_gemini,
    load_transcripts,
)


def main() -> int:
    if not os.environ.get("GEMINI_API_KEY", "").strip():
        print("SKIP: GEMINI_API_KEY is not set. Live Gemini smoke test not executed.")
        return 0

    if not os.environ.get("GEMINI_MODEL", "").strip():
        print("SKIP: GEMINI_MODEL is not set. Configure a model name before running.")
        return 0

    transcript_data = load_transcripts(DEFAULT_TRANSCRIPT_PATH)
    events_doc = extract_events_with_gemini(transcript_data)
    print(f"Live smoke test succeeded. Extracted {len(events_doc.events)} event(s).")
    print(events_doc.model_dump_json(indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
