"""Synthetic tests for multilingual transcription, separate translation, review, and UI."""

from __future__ import annotations

import copy
import json
import struct
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from streamlit.testing.v1 import AppTest

from modules.extraction.event_extraction import extract_events, extract_segments
from modules.ingestion import compute_sha256, ingest_evidence
from modules.transcription import (
    SUPPORTED_LANGUAGES,
    TRANSCRIPTION_AUDIO_EXTENSIONS,
    TRANSLATION_TARGET_LANGUAGES,
    WHISPER_TRANSCRIPTION_LANGUAGES,
    TranscriptReviewError,
    TranslationUnavailableError,
    UnsupportedLanguageError,
    UnsupportedTranslationTargetError,
    apply_segment_review,
    apply_translation_review,
    language_label,
    load_translations,
    save_translations,
    to_extraction_format,
    transcribe_audio,
    translate_audio_to_english,
    translate_transcript_segments,
    validate_transcription_language,
)


def _write_synthetic_wav(path: Path, duration_seconds: float = 4.0, sample_rate: int = 16000) -> Path:
    num_frames = int(round(duration_seconds * sample_rate))
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(struct.pack("<h", 0) * num_frames)
    return path


def _ingest_wav(tmp_path: Path, evidence_id: str, filename: str = "synthetic.wav"):
    incoming = tmp_path / "incoming" / filename
    incoming.parent.mkdir(parents=True, exist_ok=True)
    _write_synthetic_wav(incoming)
    originals_dir = tmp_path / "data" / "originals"
    processed_dir = tmp_path / "data" / "processed"
    metadata_dir = tmp_path / "data" / "metadata"
    meta = ingest_evidence(
        incoming,
        originals_dir=originals_dir,
        processed_dir=processed_dir,
        metadata_dir=metadata_dir,
        evidence_id=evidence_id,
        repo_root=tmp_path,
    )
    return meta, originals_dir / filename, metadata_dir


def _fake_segment(start: float, end: float, text: str) -> SimpleNamespace:
    return SimpleNamespace(start=start, end=end, text=text, avg_logprob=-0.2, no_speech_prob=0.05)


def _fake_info(language: str, duration: float = 4.0, prob: float = 0.96) -> SimpleNamespace:
    return SimpleNamespace(language=language, language_probability=prob, duration=duration)


# 1–8 & 10. Multilingual manual language transcription (Hindi, English, Tamil, Telugu, Kannada, Malayalam, Bengali, Punjabi)
@pytest.mark.parametrize(
    ("lang_code", "sample_text"),
    [
        ("hi", "मैंने 15,000 रुपये भेजे थे।"),
        ("en", "I transferred fifteen thousand rupees yesterday."),
        ("ta", "நான் நேற்று 15,000 ரூபாய் அனுப்பினேன்."),
        ("te", "నేను నిన్న 15,000 రూపాయలు పంపాను."),
        ("kn", "ನಾನು ನಿನ್ನೆ 15,000 ರೂಪಾಯಿ ಕಳುಹಿಸಿದೆ."),
        ("ml", "ഞാൻ ഇന്നലെ 15,000 രൂപ അയച്ചു."),
        ("bn", "আমি গতকাল ১৫,০০০ টাকা পাঠিয়েছি।"),
        ("pa", "ਮੈਂ ਕੱਲ੍ਹ 15,000 ਰੁਪਏ ਭੇਜੇ ਸਨ।"),
    ],
)
def test_multilingual_manual_transcription(tmp_path, lang_code, sample_text):
    meta, stored_audio, meta_dir = _ingest_wav(tmp_path, evidence_id=f"EV-ML-{lang_code.upper()}")
    original_hash = compute_sha256(stored_audio)

    fake_model = mock.MagicMock()
    fake_model.transcribe.return_value = (
        [_fake_segment(0.5, 3.5, sample_text)],
        _fake_info(language=lang_code),
    )

    with mock.patch("modules.transcription.transcribe.WhisperModel", return_value=fake_model):
        result = transcribe_audio(
            meta.evidence_id,
            language=lang_code,
            metadata_dir=meta_dir,
            repo_root=tmp_path,
        )

    assert fake_model.transcribe.call_args.kwargs["language"] == lang_code
    assert fake_model.transcribe.call_args.kwargs["vad_filter"] is False
    assert result["evidence_id"] == meta.evidence_id
    assert result["audio_sha256"] == original_hash
    assert result["language_detected"] == lang_code
    assert len(result["segments"]) == 1
    seg = result["segments"][0]
    assert seg["segment_id"] == "SEG_001"
    assert seg["start"] == 0.5
    assert seg["end"] == 3.5
    assert seg["raw_text"] == sample_text
    assert seg["display_text"] is None
    assert seg["language"] is None  # Do not falsely label segment with recording-level language
    assert seg["review_status"] == "pending"


# 9. Automatic language detection
@pytest.mark.parametrize("lang_arg", [None, "auto", "AUTO"])
def test_automatic_language_detection(tmp_path, lang_arg):
    meta, _stored_audio, meta_dir = _ingest_wav(tmp_path, evidence_id="EV-AUTO-01")

    fake_model = mock.MagicMock()
    fake_model.transcribe.return_value = (
        [_fake_segment(0.2, 3.0, "வணக்கம், payment done.")],
        _fake_info(language="ta", prob=0.88),
    )

    with mock.patch("modules.transcription.transcribe.WhisperModel", return_value=fake_model):
        result = transcribe_audio(
            meta.evidence_id,
            language=lang_arg,
            metadata_dir=meta_dir,
            repo_root=tmp_path,
        )

    assert fake_model.transcribe.call_args.kwargs["language"] is None
    assert result["language_detected"] == "ta"
    assert result["language_probability"] == 0.88
    assert result["segments"][0]["language"] is None


# 11. Unsupported language handling (Odia 'or' and invalid codes rejected before model load)
@pytest.mark.parametrize("bad_lang", ["or", "zz", "klingon"])
def test_unsupported_language_rejected_before_model_load(tmp_path, bad_lang):
    meta, _stored_audio, meta_dir = _ingest_wav(tmp_path, evidence_id="EV-BADLANG")
    assert SUPPORTED_LANGUAGES["or"].whisper_supported is False

    with mock.patch("modules.transcription.transcribe.WhisperModel") as model_cls:
        with pytest.raises(UnsupportedLanguageError):
            transcribe_audio(
                meta.evidence_id,
                language=bad_lang,
                metadata_dir=meta_dir,
                repo_root=tmp_path,
            )

    model_cls.assert_not_called()


# 12, 13, 14. Translation target selection, provenance, and original transcript preservation
@pytest.mark.parametrize("target_lang", TRANSLATION_TARGET_LANGUAGES)
def test_translation_targets_provenance_and_immutability(tmp_path, target_lang):
    transcript = {
        "evidence_id": "EV-TR-001",
        "audio_file": "synthetic_ta.wav",
        "audio_sha256": "b" * 64,
        "language_detected": "ta",
        "segments": [
            {
                "segment_id": "SEG_001",
                "start": 1.25,
                "end": 4.75,
                "raw_text": "நான் 15000 அனுப்பினேன்.",
                "display_text": "நான் 15,000 ரூபாய் அனுப்பினேன்.",
                "review_status": "reviewed",
            }
        ],
    }
    snapshot = copy.deepcopy(transcript)

    def mock_translator(text: str, src: str, dst: str) -> str:
        return f"[{src}->{dst}] {text}"

    tr_doc = translate_transcript_segments(
        transcript,
        target_language=target_lang,
        engine_name="mock-offline-ct2",
        translator=mock_translator,
    )

    # Original transcript must never be mutated
    assert transcript == snapshot
    assert tr_doc["evidence_id"] == "EV-TR-001"
    assert tr_doc["transcript_id"] == "T_EV-TR-001"
    assert tr_doc["audio_sha256"] == "b" * 64
    assert tr_doc["source_language"] == "ta"
    assert tr_doc["target_language"] == target_lang

    item = tr_doc["translations"][0]
    assert item["translation_id"] == "TR_001"
    assert item["evidence_id"] == "EV-TR-001"
    assert item["transcript_id"] == "T_EV-TR-001"
    assert item["segment_id"] == "SEG_001"
    assert item["start_time"] == 1.25
    assert item["end_time"] == 4.75
    assert item["original_text"] == "நான் 15,000 ரூபாய் அனுப்பினேன்."
    assert item["review_status"] == "pending"
    assert item["reviewed_translation"] is None
    assert item["translation_engine"]

    # Round-trip save/load
    out_path = tmp_path / "translations" / f"tr_{target_lang}.json"
    save_translations(tr_doc, out_path)
    assert load_translations(out_path) == tr_doc


def test_whisper_translate_refuses_non_english_target():
    transcript = {
        "evidence_id": "EV-TR-002",
        "language_detected": "hi",
        "segments": [{"segment_id": "SEG_001", "start": 0.0, "end": 2.0, "raw_text": "नमस्ते"}],
    }
    with pytest.raises(UnsupportedTranslationTargetError):
        translate_transcript_segments(transcript, target_language="ta", engine_name="faster-whisper-en")


def test_unavailable_offline_engine_raises_clear_error():
    transcript = {
        "evidence_id": "EV-TR-003",
        "language_detected": "ta",
        "segments": [{"segment_id": "SEG_001", "start": 0.0, "end": 2.0, "raw_text": "வணக்கம்"}],
    }
    with pytest.raises(TranslationUnavailableError):
        translate_transcript_segments(transcript, target_language="hi", engine_name="nonexistent-engine")


def test_translate_audio_to_english_verifies_sha256(tmp_path):
    meta, stored_audio, _meta_dir = _ingest_wav(tmp_path, evidence_id="EV-WEN-01")
    fake_model = mock.MagicMock()
    fake_model.transcribe.return_value = (
        [_fake_segment(0.5, 3.0, "I sent fifteen thousand rupees.")],
        _fake_info(language="hi"),
    )

    with mock.patch("faster_whisper.WhisperModel", return_value=fake_model):
        tr_doc = translate_audio_to_english(
            stored_audio,
            evidence_id=meta.evidence_id,
            expected_sha256=meta.sha256,
            source_language="hi",
        )

    assert fake_model.transcribe.call_args.kwargs["task"] == "translate"
    assert tr_doc["target_language"] == "en"
    assert tr_doc["translations"][0]["translated_text"] == "I sent fifteen thousand rupees."
    assert tr_doc["translations"][0]["review_status"] == "pending"


# 15 & 16. Human review enforcement, translation accept / edit / reject
def test_translation_review_accept_edit_reject_and_original_gate():
    transcript = {
        "evidence_id": "EV-REV-001",
        "audio_sha256": "c" * 64,
        "language_detected": "ml",
        "segments": [
            {
                "segment_id": "SEG_001",
                "start": 2.0,
                "end": 5.5,
                "raw_text": "ഞാൻ 15000 അയച്ചു.",
                "display_text": None,
                "review_status": "pending",
            }
        ],
    }

    tr_doc = translate_transcript_segments(
        transcript,
        target_language="en",
        engine_name="mock-offline",
        translator=lambda _t, _s, _d: "I sent 15000.",
    )

    # Reject requires a non-empty note
    with pytest.raises(ValueError, match="note"):
        apply_translation_review(tr_doc, "TR_001", "reject", note="   ")

    # Reject with note
    rejected = apply_translation_review(tr_doc, "TR_001", "reject", note="Currency omitted")
    assert rejected["review_status"] == "rejected"
    assert rejected["reviewed_translation"] is None
    assert rejected["translated_text"] == "I sent 15000."  # Machine text preserved

    # Edit translation
    edited = apply_translation_review(
        tr_doc,
        "TR_001",
        "edit",
        edited_text="I sent Rs 15,000.",
        note="Added currency",
    )
    assert edited["review_status"] == "edited"
    assert edited["reviewed_translation"] == "I sent Rs 15,000."

    # Accept translation
    accepted = apply_translation_review(tr_doc, "TR_001", "accept")
    assert accepted["review_status"] == "reviewed"
    assert accepted["reviewed_translation"] == "I sent 15000."

    # Even though translation is reviewed, unreviewed original transcript is STILL blocked from extraction
    with pytest.raises(TranscriptReviewError):
        to_extraction_format(transcript)


# 17 & 18. Extraction receives ONLY reviewed original-language text (never translated text) + timestamps/IDs preserved
def test_extraction_receives_original_reviewed_text_not_translation():
    transcript = {
        "evidence_id": "EV-EXT-TA1",
        "audio_sha256": "d" * 64,
        "language_detected": "ta",
        "segments": [
            {
                "segment_id": "SEG_001",
                "start": 3.2,
                "end": 7.9,
                "raw_text": "ரா எக்ஸ்ட்ராக்ட் டெக்ஸ்ட்",
                "display_text": None,
                "review_status": "pending",
            }
        ],
    }

    apply_segment_review(transcript, "SEG_001", "நான் 18 மார்ச் அன்று 15,000 ரூபாய் அனுப்பினேன்.")

    tr_doc = translate_transcript_segments(
        transcript,
        target_language="en",
        engine_name="mock-offline",
        translator=lambda _t, _s, _d: "TRANSLATED_ENGLISH_ONLY_TEXT",
    )
    apply_translation_review(tr_doc, "TR_001", "accept")

    adapted = to_extraction_format(transcript)
    adapted_serialized = json.dumps(adapted, ensure_ascii=False)
    assert "TRANSLATED_ENGLISH_ONLY_TEXT" not in adapted_serialized
    assert "நான் 18 மார்ச் அன்று 15,000 ரூபாய் அனுப்பினேன்." in adapted_serialized

    norm = extract_segments(adapted)
    assert norm == [
        {
            "evidence_id": "EV-EXT-TA1",
            "transcript_id": "T_EV-EXT-TA1",
            "segment_id": "SEG_001",
            "text": "நான் 18 மார்ச் அன்று 15,000 ரூபாய் அனுப்பினேன்.",
            "start_time": 3.2,
            "end_time": 7.9,
        }
    ]

    def mock_llm(_prompt: str) -> str:
        return json.dumps(
            {
                "schema_version": "1.0",
                "events": [
                    {
                        "event_id": "TEMP",
                        "event_type": "payment_claim",
                        "description": "Speaker stated transferring Rs 15,000 on 18 March.",
                        "actors": [],
                        "location": None,
                        "event_date": None,
                        "date_precision": "approximate",
                        "confidence": 0.9,
                        "source": {
                            "evidence_id": "EV-EXT-TA1",
                            "transcript_id": "T_EV-EXT-TA1",
                            "segment_id": "SEG_001",
                            "quote": "நான் 18 மார்ச் அன்று 15,000 ரூபாய் அனுப்பினேன்.",
                            "start_time": 3.2,
                            "end_time": 7.9,
                        },
                        "review_status": "pending",
                    }
                ],
            },
            ensure_ascii=False,
        )

    doc = extract_events(adapted, mock_llm)
    assert len(doc.events) == 1
    src = doc.events[0].source
    assert src.evidence_id == "EV-EXT-TA1"
    assert src.transcript_id == "T_EV-EXT-TA1"
    assert src.segment_id == "SEG_001"
    assert src.start_time == 3.2
    assert src.end_time == 7.9
    assert src.quote == "நான் 18 மார்ச் அன்று 15,000 ரூபாய் அனுப்பினேன்."


# UI integration smoke test for the new Transcription page
def test_transcription_ui_page_renders_without_error(demo):
    app_path = str(Path(__file__).resolve().parent.parent / "app.py")
    at = AppTest.from_file(app_path, default_timeout=60)
    at.session_state["nav"] = "Transcription"
    at.session_state["case_id"] = demo["case_b"]
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert "Transcription" in [opt for r in at.sidebar.radio for opt in r.options]


def test_all_12_whisper_languages_and_validation_statuses():
    expected_12 = {"hi", "pa", "ur", "ta", "te", "kn", "ml", "bn", "as", "mr", "gu", "en"}
    assert set(WHISPER_TRANSCRIPTION_LANGUAGES) == expected_12
    for code in expected_12:
        assert validate_transcription_language(code) == code

    assert SUPPORTED_LANGUAGES["hi"].validation_status == "usable_with_review"
    assert SUPPORTED_LANGUAGES["ta"].validation_status == "usable_with_review"
    for exp_code in ("pa", "mr", "ml"):
        assert SUPPORTED_LANGUAGES[exp_code].validation_status == "experimental"
        assert "Experimental" in language_label(exp_code)
    assert SUPPORTED_LANGUAGES["te"].validation_status == "not_audio_validated"
    assert SUPPORTED_LANGUAGES["or"].validation_status == "unsupported"
    assert "Unsupported" in language_label("or")


def test_aac_extension_supported_in_transcription_scope(tmp_path):
    assert ".aac" in TRANSCRIPTION_AUDIO_EXTENSIONS
    incoming = tmp_path / "incoming" / "synthetic_clip.aac"
    incoming.parent.mkdir(parents=True, exist_ok=True)
    incoming.write_bytes(b"\xff\xf1\x50\x80\x00\x1f\xfcSYNTHETIC_AAC")

    originals_dir = tmp_path / "data" / "originals"
    processed_dir = tmp_path / "data" / "processed"
    metadata_dir = tmp_path / "data" / "metadata"
    meta = ingest_evidence(
        incoming,
        originals_dir=originals_dir,
        processed_dir=processed_dir,
        metadata_dir=metadata_dir,
        allowed_extensions=TRANSCRIPTION_AUDIO_EXTENSIONS,
        evidence_id="EV-AAC-001",
        repo_root=tmp_path,
    )
    assert meta.file_type == "aac"
    assert meta.sha256 == compute_sha256(originals_dir / "synthetic_clip.aac")


def test_transcription_ui_shows_experimental_and_unsupported_warnings(demo):
    app_path = str(Path(__file__).resolve().parent.parent / "app.py")

    at_ml = AppTest.from_file(app_path, default_timeout=60)
    at_ml.session_state["nav"] = "Transcription"
    at_ml.session_state["case_id"] = demo["case_b"]
    at_ml.session_state["ml_src_lang"] = "ml"
    at_ml.run()
    assert not at_ml.exception
    assert any("Experimental" in w.value for w in at_ml.warning)

    at_or = AppTest.from_file(app_path, default_timeout=60)
    at_or.session_state["nav"] = "Transcription"
    at_or.session_state["case_id"] = demo["case_b"]
    at_or.session_state["ml_src_lang"] = "or"
    at_or.run()
    assert not at_or.exception
    assert any("Unsupported" in e.value for e in at_or.error)
