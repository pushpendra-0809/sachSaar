"""SachSaar multilingual audio transcription and translation module."""

from __future__ import annotations

from typing import Any

from .adapter import TranscriptReviewError, to_extraction_format
from .languages import (
    CODE_SWITCHING_PAIRS,
    SUPPORTED_LANGUAGES,
    TRANSCRIPTION_AUDIO_EXTENSIONS,
    TRANSLATION_TARGET_LANGUAGES,
    VALIDATION_STATUS_LABELS,
    WHISPER_TRANSCRIPTION_LANGUAGES,
    LanguageSpec,
    UnsupportedLanguageError,
    language_label,
    validate_transcription_language,
    validate_translation_target,
)

__all__ = [
    "AudioChunk",
    "AudioPipelineResult",
    "CODE_SWITCHING_PAIRS",
    "DEFAULT_CHUNK_DURATION_SECONDS",
    "DEFAULT_CHUNK_SECONDS",
    "DEFAULT_LANGUAGE",
    "DEFAULT_MODEL_SIZE",
    "DEFAULT_VAD_FILTER",
    "MODEL_SIZE",
    "SUPPORTED_LANGUAGES",
    "TRANSCRIPTION_AUDIO_EXTENSIONS",
    "TRANSLATION_TARGET_LANGUAGES",
    "VALIDATION_STATUS_LABELS",
    "WHISPER_TRANSCRIPTION_LANGUAGES",
    "LanguageSpec",
    "TranscriptReviewError",
    "TranslationUnavailableError",
    "UnsupportedLanguageError",
    "UnsupportedTranslationTargetError",
    "apply_segment_review",
    "apply_translation_review",
    "available_offline_engines",
    "compute_audio_chunks",
    "get_wav_duration",
    "is_low_confidence_segment",
    "language_label",
    "load_transcript",
    "load_translations",
    "review_segments",
    "run_audio_to_events_pipeline",
    "save_transcript",
    "save_translations",
    "to_extraction_format",
    "transcribe_audio",
    "transcribe_audio_bounded",
    "translate_audio_to_english",
    "translate_transcript_segments",
    "validate_transcription_language",
    "validate_translation_target",
]

_LAZY_EXPORTS: dict[str, str] = {
    "DEFAULT_CHUNK_DURATION_SECONDS": "transcribe",
    "DEFAULT_LANGUAGE": "transcribe",
    "DEFAULT_VAD_FILTER": "transcribe",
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
    "TranslationUnavailableError": "translate",
    "UnsupportedTranslationTargetError": "translate",
    "apply_translation_review": "translate",
    "available_offline_engines": "translate",
    "load_translations": "translate",
    "save_translations": "translate",
    "translate_audio_to_english": "translate",
    "translate_transcript_segments": "translate",
}


def __getattr__(name: str) -> Any:
    submodule_name = _LAZY_EXPORTS.get(name)
    if submodule_name is not None:
        from importlib import import_module

        submodule = import_module(f".{submodule_name}", __name__)
        return getattr(submodule, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
