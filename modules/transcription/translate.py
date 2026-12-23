"""Separate offline translation component with provenance and human review.

Translations are investigator-assistance artifacts stored separately from
original transcripts. They never overwrite original transcript records and are
never passed into event extraction by default.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from modules.transcription.languages import (
    TRANSLATION_TARGET_LANGUAGES,
    UnsupportedLanguageError,
    validate_translation_target,
)

VALID_TRANSLATION_REVIEW_STATUSES = frozenset({"pending", "reviewed", "edited", "rejected"})

TranslatorCallable = Callable[[str, str, str], str]


class TranslationUnavailableError(RuntimeError):
    """Raised when no offline translation engine is available for a language pair."""


class UnsupportedTranslationTargetError(UnsupportedLanguageError):
    """Raised when an engine cannot translate to the requested target language."""


def _atomic_write_json(data: dict[str, Any], output_path: Path) -> Path:
    """Atomically write JSON data to ``output_path`` via a temporary file."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=output_path.parent,
            prefix=f".{output_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            json.dump(data, handle, ensure_ascii=False, indent=4)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, output_path)
        tmp_path = None
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink()
        raise
    return output_path


def _argostranslate_available(source_language: str, target_language: str) -> bool:
    """Check whether local offline Argos Translate has the requested language pair."""
    try:
        import argostranslate.translate as argos_translate  # type: ignore[import-not-found]

        installed = argos_translate.get_installed_languages()
        src = next((lang for lang in installed if lang.code == source_language), None)
        dst = next((lang for lang in installed if lang.code == target_language), None)
        if src is None or dst is None:
            return False
        return src.get_translation(dst) is not None
    except Exception:
        return False


def _translate_with_argos(text: str, source_language: str, target_language: str) -> str:
    """Translate text locally using Argos Translate (offline only)."""
    try:
        import argostranslate.translate as argos_translate  # type: ignore[import-not-found]
    except ImportError as exc:
        raise TranslationUnavailableError(
            "Offline text translation engine 'argostranslate' is not installed. "
            "Install an offline translation package locally or use 'faster-whisper-en' "
            "for English audio translation."
        ) from exc

    installed = argos_translate.get_installed_languages()
    src = next((lang for lang in installed if lang.code == source_language), None)
    dst = next((lang for lang in installed if lang.code == target_language), None)
    if src is None or dst is None:
        raise TranslationUnavailableError(
            f"Offline Argos Translate language pack for '{source_language}' -> '{target_language}' "
            "is not installed locally. No translation was generated."
        )
    translation = src.get_translation(dst)
    if translation is None:
        raise TranslationUnavailableError(
            f"No installed offline Argos Translate model maps '{source_language}' -> '{target_language}'."
        )
    return str(translation.translate(text)).strip()


def available_offline_engines(
    source_language: str | None = None,
    target_language: str | None = None,
) -> list[str]:
    """Return offline translation engine names available in the current environment."""
    engines: list[str] = []
    try:
        import faster_whisper  # noqa: F401

        if target_language is None or target_language.strip().lower() == "en":
            engines.append("faster-whisper-en")
    except ImportError:
        pass

    if source_language and target_language:
        if _argostranslate_available(source_language.lower(), target_language.lower()):
            engines.append("argostranslate")
    else:
        try:
            import argostranslate  # noqa: F401  # type: ignore[import-not-found]

            engines.append("argostranslate")
        except ImportError:
            pass

    return engines


def translate_audio_to_english(
    audio_path: str | Path,
    *,
    evidence_id: str,
    expected_sha256: str,
    source_language: str | None = None,
    model_size: str = "small",
    vad_filter: bool = False,
) -> dict[str, Any]:
    """Translate verified audio directly to English via Faster-Whisper's translate task.

    Faster-Whisper's built-in ``task="translate"`` ONLY outputs English and is
    strictly restricted to ``target_language == "en"``. Original evidence is
    verified via SHA-256 before decoding and never modified.
    """
    from modules.ingestion.hashing import verify_sha256
    from modules.transcription.fast_model import beam_size, get_model
    from modules.transcription.languages import validate_transcription_language

    path = Path(audio_path)
    if not path.is_file():
        raise FileNotFoundError(f"Original evidence audio not found: {path}")

    verified_hash = verify_sha256(path, expected_sha256)
    normalized_source = validate_transcription_language(source_language)

    model, _device, _compute = get_model(model_size)
    segments, info = model.transcribe(
        str(path),
        language=normalized_source,
        task="translate",
        beam_size=beam_size(),
        vad_filter=vad_filter,
    )

    transcript_id = f"T_{evidence_id}"
    detected_src = getattr(info, "language", normalized_source) or "unknown"
    records: list[dict[str, Any]] = []
    for seg in segments:
        text = seg.text.strip()
        if not text:
            continue
        start_val = max(0.0, round(float(seg.start), 2))
        end_val = max(start_val, round(float(seg.end), 2))
        idx = len(records) + 1
        records.append({
            "translation_id": f"TR_{idx:03d}",
            "evidence_id": evidence_id,
            "transcript_id": transcript_id,
            "segment_id": f"SEG_{idx:03d}",
            "start_time": start_val,
            "end_time": end_val,
            "source_language": detected_src,
            "target_language": "en",
            "original_text": None,
            "translated_text": text,
            "reviewed_translation": None,
            "translation_engine": f"faster-whisper-en ({model_size}, cpu int8)",
            "review_status": "pending",
            "reviewer_note": None,
        })

    return {
        "evidence_id": evidence_id,
        "transcript_id": transcript_id,
        "audio_sha256": verified_hash,
        "source_language": detected_src,
        "target_language": "en",
        "translation_engine": f"faster-whisper-en ({model_size}, cpu int8)",
        "translations": records,
    }


def translate_transcript_segments(
    transcript_data: dict[str, Any],
    target_language: str,
    *,
    source_language: str | None = None,
    engine_name: str = "argostranslate",
    translator: TranslatorCallable | None = None,
    prefer_reviewed_text: bool = True,
) -> dict[str, Any]:
    """Translate transcript segments into a separate provenance-linked document.

    - Never modifies ``transcript_data``.
    - Rejects unsupported target languages.
    - Explicitly refuses to misuse ``faster-whisper-en`` for non-English targets
      or text-only translation without audio.
    - Raises ``TranslationUnavailableError`` if no local offline engine is
      available rather than fabricating translations.
    """
    if not isinstance(transcript_data, dict):
        raise ValueError("transcript_data must be a dictionary.")

    evidence_id = transcript_data.get("evidence_id")
    if not isinstance(evidence_id, str) or not evidence_id.strip():
        raise ValueError("Transcript is missing evidence_id.")
    evidence_id = evidence_id.strip()

    segments = transcript_data.get("segments")
    if not isinstance(segments, list):
        raise ValueError("Transcript segments must be a list.")

    target = validate_translation_target(target_language)

    resolved_source = (
        source_language.strip().lower()
        if isinstance(source_language, str) and source_language.strip()
        else (transcript_data.get("language_detected") or "unknown")
    )

    if engine_name == "faster-whisper-en" and target != "en":
        raise UnsupportedTranslationTargetError(
            "Faster-Whisper's built-in translate task only translates audio into English ('en'). "
            f"Use a separate offline text translation engine for target language '{target}'."
        )

    if translator is None:
        if engine_name == "argostranslate":
            translator_fn: TranslatorCallable = _translate_with_argos
            resolved_engine = "argostranslate"
        elif engine_name == "faster-whisper-en":
            raise TranslationUnavailableError(
                "Engine 'faster-whisper-en' translates verified audio directly via "
                "translate_audio_to_english(), not text segments."
            )
        else:
            raise TranslationUnavailableError(
                f"Offline translation engine '{engine_name}' is not available. "
                "No external AI service will be called and no translation was fabricated."
            )
    else:
        translator_fn = translator
        resolved_engine = engine_name

    transcript_id = f"T_{evidence_id}"
    audio_sha256 = transcript_data.get("audio_sha256")

    records: list[dict[str, Any]] = []
    for idx, seg in enumerate(segments, start=1):
        if not isinstance(seg, dict):
            raise ValueError(f"Segment at index {idx - 1} must be a dictionary.")

        segment_id = seg.get("segment_id")
        if not isinstance(segment_id, str) or not segment_id.strip():
            raise ValueError(f"Segment at index {idx - 1} is missing a valid segment_id.")
        segment_id = segment_id.strip()

        display_text = seg.get("display_text")
        raw_text = seg.get("raw_text")
        if prefer_reviewed_text and isinstance(display_text, str) and display_text.strip():
            source_text = display_text.strip()
            source_text_kind = "reviewed"
        elif isinstance(raw_text, str) and raw_text.strip():
            source_text = raw_text.strip()
            source_text_kind = "raw"
        else:
            raise ValueError(f"Segment {segment_id} has no text available to translate.")

        if resolved_source == target:
            translated_text = source_text
            used_engine = "identity (same language)"
        else:
            translated_text = translator_fn(source_text, resolved_source, target).strip()
            used_engine = resolved_engine

        records.append({
            "translation_id": f"TR_{idx:03d}",
            "evidence_id": evidence_id,
            "transcript_id": transcript_id,
            "segment_id": segment_id,
            "start_time": seg.get("start"),
            "end_time": seg.get("end"),
            "source_language": resolved_source,
            "target_language": target,
            "source_text_kind": source_text_kind,
            "original_text": source_text,
            "translated_text": translated_text,
            "reviewed_translation": None,
            "translation_engine": used_engine,
            "review_status": "pending",
            "reviewer_note": None,
        })

    return {
        "evidence_id": evidence_id,
        "transcript_id": transcript_id,
        "audio_sha256": audio_sha256,
        "source_language": resolved_source,
        "target_language": target,
        "translation_engine": resolved_engine,
        "translations": records,
    }


def apply_translation_review(
    translation_doc: dict[str, Any],
    translation_id: str,
    action: str,
    *,
    edited_text: str | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    """Record a human review decision (``accept``, ``edit``, or ``reject``) on a translation.

    - Preserves ``original_text`` and machine ``translated_text`` unmodified.
    - ``accept`` sets ``review_status = "reviewed"`` and copies ``translated_text``
      into ``reviewed_translation``.
    - ``edit`` requires non-empty ``edited_text``, sets ``review_status = "edited"``
      and stores ``edited_text.strip()`` in ``reviewed_translation``.
    - ``reject`` requires a non-empty ``note``, sets ``review_status = "rejected"``
      and clears ``reviewed_translation`` to ``None``.
    """
    action_norm = action.strip().lower()
    if action_norm not in {"accept", "edit", "reject"}:
        raise ValueError(f"Unsupported review action '{action}'. Use 'accept', 'edit', or 'reject'.")

    items = translation_doc.get("translations")
    if not isinstance(items, list):
        raise ValueError("translation_doc must contain a 'translations' list.")

    target_item = next((t for t in items if t.get("translation_id") == translation_id), None)
    if target_item is None:
        raise KeyError(f"Translation '{translation_id}' not found.")

    if action_norm == "accept":
        machine_text = target_item.get("translated_text")
        if not isinstance(machine_text, str) or not machine_text.strip():
            raise ValueError(f"Translation '{translation_id}' has no translated_text to accept.")
        target_item["reviewed_translation"] = machine_text.strip()
        target_item["review_status"] = "reviewed"
        target_item["reviewer_note"] = note.strip() if isinstance(note, str) and note.strip() else None
    elif action_norm == "edit":
        if not isinstance(edited_text, str) or not edited_text.strip():
            raise ValueError("Editing a translation requires non-empty edited_text.")
        target_item["reviewed_translation"] = edited_text.strip()
        target_item["review_status"] = "edited"
        target_item["reviewer_note"] = note.strip() if isinstance(note, str) and note.strip() else None
    else:  # reject
        if not isinstance(note, str) or not note.strip():
            raise ValueError("Rejecting a translation requires a non-empty reviewer note.")
        target_item["reviewed_translation"] = None
        target_item["review_status"] = "rejected"
        target_item["reviewer_note"] = note.strip()

    return target_item


def save_translations(translation_doc: dict[str, Any], output_path: str | Path) -> Path:
    """Atomically save a translation document JSON to disk."""
    return _atomic_write_json(translation_doc, Path(output_path))


def load_translations(path: str | Path) -> dict[str, Any]:
    """Load a saved translation document JSON from disk."""
    with Path(path).open("r", encoding="utf-8") as handle:
        return json.load(handle)


__all__ = [
    "TRANSLATION_TARGET_LANGUAGES",
    "TranslationUnavailableError",
    "UnsupportedTranslationTargetError",
    "VALID_TRANSLATION_REVIEW_STATUSES",
    "apply_translation_review",
    "available_offline_engines",
    "load_translations",
    "save_translations",
    "translate_audio_to_english",
    "translate_transcript_segments",
]
