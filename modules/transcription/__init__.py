"""SachSaar Hindi/Hinglish audio transcription module."""

from __future__ import annotations

from typing import Any

from .adapter import TranscriptReviewError, to_extraction_format

__all__ = [
    "AudioChunk",
    "AudioPipelineResult",
    "DEFAULT_CHUNK_DURATION_SECONDS",
    "DEFAULT_CHUNK_SECONDS",
    "DEFAULT_LANGUAGE",
    "DEFAULT_MODEL_SIZE",
    "MODEL_SIZE",
    "TranscriptReviewError",
    "apply_segment_review",
    "compute_audio_chunks",
    "get_wav_duration",
    "is_low_confidence_segment",
    "load_transcript",
    "review_segments",
    "run_audio_to_events_pipeline",
    "save_transcript",
    "to_extraction_format",
    "transcribe_audio",
    "transcribe_audio_bounded",
]

_LAZY_EXPORTS: dict[str, str] = {
    "DEFAULT_CHUNK_DURATION_SECONDS": "transcribe",
    "DEFAULT_LANGUAGE": "transcribe",
    "MODEL_SIZE": "transcribe",
    "transcribe_audio": "transcribe",
    "apply_segment_review": "review_transcript",
    "load_transcript": "review_transcript",
    "review_segments": "review_transcript",
    "save_transcript": "review_transcript",
    "AudioChunk": "pipeline",
    "AudioPipelineResult": "pipeline",
    "DEFAULT_CHUNK_SECONDS": "pipeline",
    "DEFAULT_MODEL_SIZE": "pipeline",
    "compute_audio_chunks": "pipeline",
    "get_wav_duration": "pipeline",
    "is_low_confidence_segment": "pipeline",
    "run_audio_to_events_pipeline": "pipeline",
    "transcribe_audio_bounded": "pipeline",
}


def __getattr__(name: str) -> Any:
    submodule_name = _LAZY_EXPORTS.get(name)
    if submodule_name is not None:
        from importlib import import_module

        submodule = import_module(f".{submodule_name}", __name__)
        return getattr(submodule, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
