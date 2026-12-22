
"""Local Hindi/Hinglish audio transcription with evidence provenance."""

import json
import time
from pathlib import Path

from faster_whisper import WhisperModel
import sys

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from modules.ingestion.metadata import load_evidence_metadata
from modules.ingestion.hashing import verify_sha256

MODEL_SIZE = "small"


def transcribe_audio(
    evidence_id: str,
    model_size: str = MODEL_SIZE,
) -> dict:
    """
    Transcribe an ingested audio file after verifying its SHA-256 hash.

    Original evidence is read-only. This function returns data and does not
    overwrite existing transcript files.
    """

    # 1. Load ingestion metadata
    metadata = load_evidence_metadata(evidence_id)

    # 2. Resolve original evidence path
    audio_path = (REPO_ROOT / metadata.storage_path).resolve()

    if not audio_path.is_file():
        raise FileNotFoundError(
            f"Original evidence file not found: {audio_path}"
        )

    # 3. Verify evidence integrity before processing
    verified_hash = verify_sha256(
        audio_path,
        metadata.sha256,
    )

    print(f"Evidence verified: {evidence_id}")

    # 4. Load Faster-Whisper
    load_start = time.time()

    model = WhisperModel(
        model_size,
        device="cpu",
        compute_type="int8",
    )

    model_load_time = round(time.time() - load_start, 2)

    # 5. Transcribe audio locally
    start_time = time.time()

    segments, info = model.transcribe(
        str(audio_path),
        language="hi",
        task="transcribe",
        beam_size=5,
        vad_filter=True,
    )

    transcript_segments = []

    for segment in segments:
        transcript_segments.append({
            "segment_id": f"SEG_{len(transcript_segments) + 1:03d}",
            "start": round(segment.start, 2),
            "end": round(segment.end, 2),
            "raw_text": segment.text.strip(),
            "display_text": None,
            "language": None,
            "avg_logprob": round(segment.avg_logprob, 4),
            "no_speech_prob": round(segment.no_speech_prob, 4),
            "review_status": "pending",
        })

    processing_time = round(time.time() - start_time, 2)

    # 6. Return transcription result
    return {
        "evidence_id": metadata.evidence_id,
        "audio_file": metadata.original_filename,
        "audio_sha256": verified_hash,
        "language_detected": info.language,
        "language_probability": round(info.language_probability, 4),
        "duration_seconds": round(info.duration, 2),
        "model": model_size,
        "device": "cpu",
        "compute_type": "int8",
        "model_load_time_seconds": model_load_time,
        "processing_time_seconds": processing_time,
        "segments": transcript_segments,
    }


if __name__ == "__main__":
    result = transcribe_audio("EV-40192C504634")

    output_path = (
        REPO_ROOT
        / "data"
        / "synthetic_cases"
        / "transcript_sample_2_new.json"
    )

    output_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=4),
        encoding="utf-8",
    )

    print("\nTranscription completed!")
    print(f"Segments: {len(result['segments'])}")
    print(f"Processing time: {result['processing_time_seconds']} seconds")
    print(f"Output: {output_path}")
