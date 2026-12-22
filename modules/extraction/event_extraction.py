
# event_extraction.py

import json
import uuid
from pathlib import Path
from typing import Callable

try:
    from .event_models import EventsDocument
    from .gemini_client import gemini_generate
except ImportError:
    from event_models import EventsDocument
    from gemini_client import gemini_generate


MODULE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = MODULE_DIR.parents[1]
PROMPT_PATH = MODULE_DIR / "event_extraction_prompt.txt"
DEFAULT_TRANSCRIPT_PATH = (
    PROJECT_ROOT / "data" / "synthetic_cases" / "sample_transcript.json"
)
DEFAULT_OUTPUT_PATH = PROJECT_ROOT / "events.json"
TRANSCRIPT_PLACEHOLDER = "{transcript_segments}"


def load_transcripts(path: str | Path | None = None) -> dict:
    """Load transcript data from a JSON file."""

    transcript_path = (
        DEFAULT_TRANSCRIPT_PATH if path is None else Path(path)
    )

    if not transcript_path.is_file():
        raise FileNotFoundError(
            f"Transcript file not found: {transcript_path}"
        )

    try:
        with transcript_path.open("r", encoding="utf-8") as file:
            data = json.load(file)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Invalid JSON in transcript file: {transcript_path}"
        ) from exc

    if not isinstance(data, dict):
        raise ValueError("Transcript file root must be a JSON object.")

    return data


def load_prompt(path: str | Path = PROMPT_PATH) -> str:
    """Load extraction instructions from disk."""

    prompt_path = Path(path)

    if not prompt_path.is_file():
        raise FileNotFoundError(
            f"Prompt file not found: {prompt_path}"
        )

    with prompt_path.open("r", encoding="utf-8") as file:
        return file.read()


def extract_segments(transcript_data: dict) -> list[dict]:
    """
    Normalize transcript segments from the synthetic transcript contract.

    Expected input shape:
    {
        "schema_version": "1.0",
        "transcripts": [
            {
                "transcript_id": "T001",
                "evidence_id": "EV001",  # optional; defaults to transcript_id
                "segments": [
                    {
                        "segment_id": "S001",
                        "text": "...",
                        "start_time": 0.0,
                        "end_time": 5.0
                    }
                ]
            }
        ]
    }
    """

    if not isinstance(transcript_data, dict):
        raise ValueError("transcript_data must be a dictionary.")

    if "transcripts" not in transcript_data:
        raise ValueError(
            "transcript_data is missing required 'transcripts' key."
        )

    transcripts = transcript_data["transcripts"]
    if not isinstance(transcripts, list):
        raise ValueError("'transcripts' field must be a list.")

    segments: list[dict] = []
    seen_keys: set[tuple[str, str]] = set()

    for transcript_idx, transcript in enumerate(transcripts):
        if not isinstance(transcript, dict):
            raise ValueError(
                f"Transcript at index {transcript_idx} must be a dictionary."
            )

        transcript_id = transcript.get("transcript_id")
        if not isinstance(transcript_id, str) or not transcript_id:
            raise ValueError(
                f"Transcript at index {transcript_idx} is missing a valid 'transcript_id'."
            )

        transcript_evidence_id = transcript.get("evidence_id")
        raw_segments = transcript.get("segments", [])
        if not isinstance(raw_segments, list):
            raise ValueError(
                f"'segments' for transcript {transcript_id} must be a list."
            )

        for seg_idx, segment in enumerate(raw_segments):
            if not isinstance(segment, dict):
                raise ValueError(
                    f"Segment {seg_idx} in transcript {transcript_id} must be a dictionary."
                )

            segment_id = segment.get("segment_id")
            if not isinstance(segment_id, str) or not segment_id:
                raise ValueError(
                    f"Segment {seg_idx} in transcript {transcript_id} is missing a valid 'segment_id'."
                )

            text = segment.get("text")
            if not isinstance(text, str):
                raise ValueError(
                    f"Segment {segment_id} in transcript {transcript_id} is missing 'text'."
                )

            key = (transcript_id, segment_id)
            if key in seen_keys:
                raise ValueError(
                    f"Duplicate segment ({transcript_id}, {segment_id}) found."
                )
            seen_keys.add(key)

            evidence_id = (
                segment.get("evidence_id")
                or transcript_evidence_id
                or transcript_id
            )

            segments.append({
                "evidence_id": evidence_id,
                "transcript_id": transcript_id,
                "segment_id": segment_id,
                "text": text,
                "start_time": segment.get("start_time"),
                "end_time": segment.get("end_time"),
            })

    return segments


def build_prompt(
    segments: list[dict],
    prompt_template: str | None = None,
) -> str:
    """Inject serialized transcript segments into the extraction prompt."""

    template = load_prompt() if prompt_template is None else prompt_template

    if TRANSCRIPT_PLACEHOLDER not in template:
        raise ValueError(
            f"Prompt template is missing placeholder: {TRANSCRIPT_PLACEHOLDER}"
        )

    return template.replace(
        TRANSCRIPT_PLACEHOLDER,
        json.dumps(
            segments,
            ensure_ascii=False,
            indent=2,
        ),
    )


def verify_source_pointers(
    events_document: EventsDocument,
    segments: list[dict],
) -> None:
    """
    Verify that each event points to a valid transcript segment,
    preserves evidence identity and timestamps, and quotes the original text.
    """

    segment_lookup = {
        (segment["transcript_id"], segment["segment_id"]): segment
        for segment in segments
    }

    for event in events_document.events:
        source = event.source

        key = (
            source.transcript_id,
            source.segment_id,
        )

        original_segment = segment_lookup.get(key)

        if original_segment is None:
            raise ValueError(
                f"Invalid source pointer for event {event.event_id}"
            )

        expected_evidence_id = original_segment.get(
            "evidence_id",
            original_segment["transcript_id"],
        )
        if source.evidence_id != expected_evidence_id:
            raise ValueError(
                f"Invalid evidence_id for event {event.event_id}"
            )

        if source.quote not in original_segment["text"]:
            raise ValueError(
                f"Source quote mismatch for event {event.event_id}"
            )

        # Timestamps must originate from the transcript segment.
        if source.start_time != original_segment["start_time"]:
            raise ValueError(
                f"Invalid start_time for event {event.event_id}"
            )

        if source.end_time != original_segment["end_time"]:
            raise ValueError(
                f"Invalid end_time for event {event.event_id}"
            )


def extract_events(
    transcript_data: dict,
    llm_call: Callable[[str], str],
) -> EventsDocument:
    """
    Extract events from transcript data.

    llm_call:
        A function that accepts a prompt string and returns
        the raw JSON response from the selected LLM.
    """

    segments = extract_segments(transcript_data)

    if not segments:
        return EventsDocument(events=[])

    prompt = build_prompt(segments)
    raw_response = llm_call(prompt)

    if not isinstance(raw_response, str):
        raise ValueError("LLM response must be a JSON string.")

    # Parse JSON
    try:
        parsed_response = json.loads(raw_response)
    except json.JSONDecodeError as exc:
        raise ValueError(
            "LLM returned invalid JSON."
        ) from exc

    if not isinstance(parsed_response, dict):
        raise ValueError("LLM response must be a JSON object.")

    events_raw = parsed_response.get("events")
    if not isinstance(events_raw, list):
        raise ValueError("LLM response 'events' field must be a list.")

    # Assign unique event IDs and pending review status in application code.
    for event in events_raw:
        if not isinstance(event, dict):
            raise ValueError("Each extracted event must be a JSON object.")
        event["event_id"] = str(uuid.uuid4())
        event["review_status"] = "pending"

    # Strict schema validation
    events_document = EventsDocument.model_validate(
        parsed_response
    )

    # Provenance verification
    verify_source_pointers(
        events_document,
        segments,
    )

    return events_document


def extract_events_with_gemini(
    transcript_data: dict,
    *,
    model: str | None = None,
) -> EventsDocument:
    """
    Extract validated events from synthetic transcript data using Gemini.

    Reuses extract_events() so prompt construction, JSON parsing, Pydantic
    validation, UUID assignment, pending review status enforcement, and source
    pointer verification remain centralized in one place.
    """

    return extract_events(
        transcript_data,
        lambda prompt: gemini_generate(prompt, model=model),
    )


def save_events(
    events_document: EventsDocument,
    output_path: str | Path = DEFAULT_OUTPUT_PATH,
) -> Path:
    """Save validated events to JSON and return the written path."""

    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    with path.open("w", encoding="utf-8") as file:
        json.dump(
            events_document.model_dump(mode="json"),
            file,
            ensure_ascii=False,
            indent=2,
        )

    return path


if __name__ == "__main__":
    print(
        "SachSaar Event Extraction module loaded."
    )
