"""Supported language definitions and validation for SachSaar transcription & translation."""

from __future__ import annotations

from dataclasses import dataclass


class UnsupportedLanguageError(ValueError):
    """Raised when a requested transcription or translation language is unsupported."""


VALIDATION_STATUS_LABELS: dict[str, str] = {
    "usable_with_review": "Usable with human review",
    "experimental": "Experimental",
    "not_audio_validated": "Not audio-validated",
    "unsupported": "Unsupported by Whisper",
}

TRANSCRIPTION_AUDIO_EXTENSIONS: frozenset[str] = frozenset(
    {".wav", ".mp3", ".m4a", ".flac", ".ogg", ".aac"}
)


@dataclass(frozen=True)
class LanguageSpec:
    """Metadata for a language in SachSaar's multilingual workflow."""

    code: str
    name: str
    native_name: str
    region_group: str
    whisper_supported: bool
    translation_target: bool
    validation_status: str
    notes: str = ""


SUPPORTED_LANGUAGES: dict[str, LanguageSpec] = {
    # North Indian languages
    "hi": LanguageSpec(
        "hi", "Hindi", "हिन्दी", "North Indian", True, True, "usable_with_review",
        "Natural Hindi/Hinglish usable with human review (Whisper small); spoken English numerals may require correction.",
    ),
    "pa": LanguageSpec(
        "pa", "Punjabi", "ਪੰਜਾਬੀ", "North Indian", True, True, "experimental",
        "Experimental on Whisper small: auto-detection falls back to Devanagari/Hindi; forcing manual 'pa' can produce gibberish.",
    ),
    "ur": LanguageSpec(
        "ur", "Urdu", "اردو", "North Indian", True, False, "not_audio_validated",
        "Technically supported by Faster-Whisper tokenizer; not yet validated on synthetic audio.",
    ),
    # South Indian languages
    "ta": LanguageSpec(
        "ta", "Tamil", "தமிழ்", "South Indian", True, True, "usable_with_review",
        "Usable with human review on Whisper small (auto-detected reliably on synthetic Tamil audio; supports Tanglish review).",
    ),
    "te": LanguageSpec(
        "te", "Telugu", "తెలుగు", "South Indian", True, True, "not_audio_validated",
        "Technically supported by Faster-Whisper tokenizer; not yet validated on synthetic audio.",
    ),
    "kn": LanguageSpec(
        "kn", "Kannada", "ಕನ್ನಡ", "South Indian", True, True, "not_audio_validated",
        "Technically supported by Faster-Whisper tokenizer; not yet validated on synthetic audio.",
    ),
    "ml": LanguageSpec(
        "ml", "Malayalam", "മലയാളം", "South Indian", True, True, "experimental",
        "Experimental on Whisper small: original-script transcription fails or drifts to English; offline English translation is stronger.",
    ),
    # East Indian languages
    "bn": LanguageSpec(
        "bn", "Bengali", "বাংলা", "East Indian", True, True, "not_audio_validated",
        "Technically supported by Faster-Whisper tokenizer; not yet validated on synthetic audio.",
    ),
    "or": LanguageSpec(
        "or", "Odia", "ଓଡ଼ିଆ", "East Indian", False, False, "unsupported",
        "Not included in Faster-Whisper's 100-language tokenizer.",
    ),
    "as": LanguageSpec(
        "as", "Assamese", "অসমীয়া", "East Indian", True, False, "not_audio_validated",
        "Technically supported by Faster-Whisper tokenizer; not yet validated on synthetic audio.",
    ),
    # West Indian languages
    "mr": LanguageSpec(
        "mr", "Marathi", "मराठी", "West Indian", True, True, "experimental",
        "Experimental on Whisper small: may omit segments under background chatter; offline English translation recovered more speech.",
    ),
    "gu": LanguageSpec(
        "gu", "Gujarati", "ગુજરાતી", "West Indian", True, False, "not_audio_validated",
        "Technically supported by Faster-Whisper tokenizer; not yet validated on synthetic audio.",
    ),
    # Other
    "en": LanguageSpec(
        "en", "English", "English", "Other", True, True, "not_audio_validated",
        "Technically supported by Faster-Whisper tokenizer; English-only synthetic audio not yet validated separately.",
    ),
}

WHISPER_TRANSCRIPTION_LANGUAGES: tuple[str, ...] = tuple(
    code for code, spec in SUPPORTED_LANGUAGES.items() if spec.whisper_supported
)

TRANSLATION_TARGET_LANGUAGES: tuple[str, ...] = tuple(
    code for code, spec in SUPPORTED_LANGUAGES.items() if spec.translation_target
)

CODE_SWITCHING_PAIRS: tuple[str, ...] = (
    "hi+en",
    "ta+en",
    "te+en",
    "ml+en",
    "kn+en",
)


def _whisper_tokenizer_codes() -> frozenset[str]:
    """Return Faster-Whisper's tokenizer language codes if faster-whisper is installed."""
    try:
        from faster_whisper.tokenizer import _LANGUAGE_CODES

        return frozenset(_LANGUAGE_CODES)
    except Exception:
        return frozenset(WHISPER_TRANSCRIPTION_LANGUAGES)


def validate_transcription_language(language: str | None) -> str | None:
    """Validate and normalize a transcription language argument.

    - ``None`` or ``"auto"`` (case-insensitive) returns ``None`` to enable
      Faster-Whisper automatic language detection.
    - Known Whisper-supported ISO 639-1 codes are returned in lowercase.
    - Unsupported codes (including ``"or"``/Odia or unknown strings) raise
      ``UnsupportedLanguageError``.
    """
    if language is None:
        return None
    if not isinstance(language, str):
        raise UnsupportedLanguageError(
            f"Language must be a language code string, 'auto', or None; got {type(language).__name__}."
        )

    cleaned = language.strip().lower()
    if not cleaned or cleaned == "auto":
        return None

    spec = SUPPORTED_LANGUAGES.get(cleaned)
    if spec is not None and not spec.whisper_supported:
        raise UnsupportedLanguageError(
            f"Language '{cleaned}' ({spec.name}) is not supported by Faster-Whisper: {spec.notes}"
        )

    tokenizer_codes = _whisper_tokenizer_codes()
    if cleaned not in tokenizer_codes:
        supported_list = ", ".join(WHISPER_TRANSCRIPTION_LANGUAGES)
        raise UnsupportedLanguageError(
            f"Unsupported transcription language '{language}'. "
            f"Use 'auto' for detection or one of: {supported_list}."
        )

    return cleaned


def validate_translation_target(target_language: str) -> str:
    """Validate and normalize a translation target language code."""
    if not isinstance(target_language, str) or not target_language.strip():
        raise UnsupportedLanguageError("Target translation language must be a non-empty string.")

    cleaned = target_language.strip().lower()
    if cleaned not in TRANSLATION_TARGET_LANGUAGES:
        supported_list = ", ".join(TRANSLATION_TARGET_LANGUAGES)
        raise UnsupportedLanguageError(
            f"Unsupported translation target language '{target_language}'. "
            f"Supported targets: {supported_list}."
        )
    return cleaned


def language_label(code: str | None) -> str:
    """Return a human-readable display label including validation status."""
    if code is None or str(code).strip().lower() == "auto":
        return "Auto-detect (Whisper recording-level — recommended default)"
    cleaned = str(code).strip().lower()
    spec = SUPPORTED_LANGUAGES.get(cleaned)
    if spec is None:
        return cleaned
    status_text = VALIDATION_STATUS_LABELS.get(spec.validation_status, spec.validation_status)
    return f"{spec.name} ({spec.native_name}) [{spec.code}] — {spec.region_group} ({status_text})"
