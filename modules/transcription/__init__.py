"""SachSaar Hindi/Hinglish audio transcription module."""

from __future__ import annotations

from typing import Any

from .adapter import TranscriptReviewError, to_extraction_format

__all__ = [
    "DEFAULT_CHUNK_DURATION_SECONDS",
    "DEFAULT_LANGUAGE",
    "MODEL_SIZE",
    "TranscriptReviewError",
    "apply_segment_review",
    "load_transcript",
    "review_segments",
    "save_transcript",
    "to_extraction_format",
    "transcribe_audio",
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
}


def __getattr__(name: str) -> Any:
    submodule_name = _LAZY_EXPORTS.get(name)
    if submodule_name is not None:
        from importlib import import_module

        submodule = import_module(f".{submodule_name}", __name__)
        return getattr(submodule, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
