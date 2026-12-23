"""Multilingual audio transcription, human review, and separate translation screen."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

import streamlit as st

from modules.ingestion import (
    DuplicateEvidenceError,
    HashMismatchError,
    compute_sha256,
    ingest_evidence,
    load_evidence_metadata,
)
from modules.transcription import (
    SUPPORTED_LANGUAGES,
    TRANSCRIPTION_AUDIO_EXTENSIONS,
    TRANSLATION_TARGET_LANGUAGES,
    VALIDATION_STATUS_LABELS,
    TranscriptReviewError,
    TranslationUnavailableError,
    UnsupportedLanguageError,
    UnsupportedTranslationTargetError,
    apply_segment_review,
    apply_translation_review,
    available_offline_engines,
    language_label,
    load_transcript,
    load_translations,
    save_transcript,
    save_translations,
    to_extraction_format,
    transcribe_audio,
    translate_audio_to_english,
    translate_transcript_segments,
)
from ui.config import get_settings
from ui.db import repo
from ui.demo import is_demo
from ui.screens.components import badge, empty, esc, info, page_header, show
from ui.screens.state import current_case_id

STATUS_BADGE = {
    "pending": ("○ Pending review", "neutral"),
    "reviewed": ("✓ Reviewed", "accepted"),
    "edited": ("✎ Edited", "edited"),
    "rejected": ("✕ Rejected", "rejected"),
}


def _storage_dirs() -> tuple[Path, Path, Path, Path, Path]:
    """Return isolated storage directories under SACHSAAR_HOME (never mutates repo originals)."""
    home = get_settings().home
    originals = home / "multilingual" / "originals"
    processed = home / "multilingual" / "processed"
    metadata = home / "multilingual" / "metadata"
    transcripts = home / "multilingual" / "transcripts"
    translations = home / "multilingual" / "translations"
    for folder in (originals, processed, metadata, transcripts, translations):
        folder.mkdir(parents=True, exist_ok=True)
    return originals, processed, metadata, transcripts, translations


def _list_available_audio() -> list[dict[str, Any]]:
    """Collect synthetic audio candidates from ingested store, active case, and bundled fixtures."""
    originals, _processed, metadata_dir, _transcripts, _translations = _storage_dirs()
    candidates: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    # 1. Previously ingested audio under SACHSAAR_HOME/multilingual/metadata
    for meta_file in sorted(metadata_dir.glob("*.json")):
        try:
            meta = load_evidence_metadata(meta_file.stem, metadata_dir=metadata_dir)
            audio_path = (get_settings().home / meta.storage_path).resolve()
            if audio_path.is_file():
                seen_paths.add(str(audio_path))
                candidates.append({
                    "label": f"{meta.evidence_id} · {meta.original_filename} (ingested)",
                    "evidence_id": meta.evidence_id,
                    "path": audio_path,
                    "sha256": meta.sha256,
                    "ingested": True,
                })
        except Exception:
            continue

    # 2. Audio files in the currently selected case
    cid = current_case_id()
    if cid:
        audio_suffixes = {ext.lstrip(".") for ext in TRANSCRIPTION_AUDIO_EXTENSIONS}
        for ev in repo.list_evidence(cid, role="evidence"):
            if ev.source_meta.get("kind") == "audio" or ev.detected_type in audio_suffixes:
                p = Path(ev.stored_path).resolve()
                if p.is_file() and str(p) not in seen_paths:
                    seen_paths.add(str(p))
                    candidates.append({
                        "label": f"{ev.evidence_id} · {ev.original_filename} (case {cid})",
                        "evidence_id": ev.evidence_id,
                        "path": p,
                        "sha256": ev.sha256,
                        "ingested": False,
                    })

    # 3. Bundled synthetic audio fixtures
    synth_dir = get_settings().synthetic_dir
    if synth_dir.is_dir():
        for audio_file in sorted(synth_dir.glob("*/*.wav")):
            resolved = audio_file.resolve()
            if str(resolved) not in seen_paths:
                seen_paths.add(str(resolved))
                candidates.append({
                    "label": f"{audio_file.parent.name}/{audio_file.name} (synthetic fixture)",
                    "evidence_id": None,
                    "path": resolved,
                    "sha256": None,
                    "ingested": False,
                })

    return candidates


def _ensure_ingested(item: dict[str, Any]) -> tuple[str, Path, str]:
    """Ensure a selected audio file is preserved in SACHSAAR_HOME originals with SHA-256 metadata."""
    originals, processed, metadata_dir, _transcripts, _translations = _storage_dirs()
    home = get_settings().home
    if item["ingested"] and item["evidence_id"]:
        return item["evidence_id"], item["path"], item["sha256"]

    source_path: Path = item["path"]
    source_hash = compute_sha256(source_path)

    # Reuse existing metadata if identical content was already ingested
    for meta_file in sorted(metadata_dir.glob("*.json")):
        try:
            meta = load_evidence_metadata(meta_file.stem, metadata_dir=metadata_dir)
            if meta.sha256 == source_hash:
                return meta.evidence_id, (home / meta.storage_path).resolve(), meta.sha256
        except Exception:
            continue

    meta = ingest_evidence(
        source_path,
        originals_dir=originals,
        processed_dir=processed,
        metadata_dir=metadata_dir,
        allowed_extensions=TRANSCRIPTION_AUDIO_EXTENSIONS,
        reject_duplicate_content=False,
        repo_root=home,
    )
    return meta.evidence_id, (home / meta.storage_path).resolve(), meta.sha256


def render() -> None:
    cid = current_case_id()
    case = repo.get_case(cid) if cid else None
    page_header(
        "Transcription",
        case=case,
        sub="Multilingual Faster-Whisper transcription, human review, and separate offline translation",
    )

    originals, processed, metadata_dir, transcripts_dir, translations_dir = _storage_dirs()
    home = get_settings().home

    # 1. Audio upload (synthetic evidence only)
    st.subheader("1. Synthetic Audio Evidence")
    if not is_demo():
        upload_types = sorted(ext.lstrip(".") for ext in TRANSCRIPTION_AUDIO_EXTENSIONS)
        uploaded = st.file_uploader(
            "Upload synthetic audio (.wav, .mp3, .m4a, .flac, .ogg, .aac)",
            type=upload_types,
            key="ml_audio_upload",
        )
        if uploaded is not None and st.button("Ingest & hash audio", key="ml_ingest_btn"):
            try:
                with tempfile.TemporaryDirectory() as tmp_dir:
                    tmp_file = Path(tmp_dir) / uploaded.name
                    tmp_file.write_bytes(uploaded.getvalue())
                    meta = ingest_evidence(
                        tmp_file,
                        originals_dir=originals,
                        processed_dir=processed,
                        metadata_dir=metadata_dir,
                        allowed_extensions=TRANSCRIPTION_AUDIO_EXTENSIONS,
                        repo_root=home,
                    )
                st.session_state["ml_ingested"] = f"Stored read-only as {meta.evidence_id} (SHA-256: {meta.sha256[:16]}…)"
                st.rerun()  # so the new file is in the list below
            except DuplicateEvidenceError as err:
                st.warning(str(err))
            except Exception as err:
                st.error(f"Audio ingestion failed: {err}")
        if stored := st.session_state.pop("ml_ingested", None):
            st.success(stored)

    candidates = _list_available_audio()
    if not candidates:
        empty(
            "No synthetic audio available",
            "Upload a synthetic audio recording above or load the synthetic demo cases from Settings.",
        )
        return

    selected_idx = st.selectbox(
        "Select audio evidence",
        range(len(candidates)),
        format_func=lambda idx: candidates[idx]["label"],
        key="ml_audio_pick",
    )
    selected = candidates[selected_idx]

    # 2. Transcription controls
    st.subheader("2. Multilingual Transcription (Original Language)")
    info(
        "Whisper's detected language is a recording-level prediction, not per-segment language "
        "identification. Segment-level language fields stay unset unless explicitly verified. "
        "VAD filtering is disabled by default so quiet speech is preserved."
    )

    language_options: list[str] = ["auto", *SUPPORTED_LANGUAGES.keys()]
    c1, c2, c3, c4 = st.columns([3, 1, 1, 1], vertical_alignment="bottom")
    chosen_lang = c1.selectbox(
        "Source language",
        language_options,
        index=0,
        format_func=language_label,
        key="ml_src_lang",
    )
    model_size = c2.selectbox("Whisper model", ["tiny", "base", "small", "medium"], index=2, key="ml_model_size")
    vad_enabled = c3.checkbox("Enable VAD filter", value=False, key="ml_vad_filter")
    run_btn = c4.button("Transcribe audio", type="primary", key="ml_run_transcribe")

    if chosen_lang in SUPPORTED_LANGUAGES:
        spec = SUPPORTED_LANGUAGES[chosen_lang]
        status_label = VALIDATION_STATUS_LABELS.get(spec.validation_status, spec.validation_status)
        if not spec.whisper_supported:
            st.error(f"{spec.name} ({chosen_lang}) — {status_label}: {spec.notes}")
        elif spec.validation_status == "experimental":
            st.warning(
                f"{spec.name} ({chosen_lang}) — {status_label}: {spec.notes} "
                "Consider using Auto-detect and offline English translation alongside human review."
            )
        elif spec.validation_status == "not_audio_validated":
            st.info(f"{spec.name} ({chosen_lang}) — {status_label}: {spec.notes}")

    evidence_id_key = selected["evidence_id"] or selected["path"].stem
    transcript_path = transcripts_dir / f"transcript_{evidence_id_key}.json"

    if run_btn:
        try:
            ev_id, _audio_path, _sha = _ensure_ingested(selected)
            transcript_path = transcripts_dir / f"transcript_{ev_id}.json"
            with st.spinner("Verifying SHA-256 and transcribing locally on CPU (int8)…"):
                result = transcribe_audio(
                    ev_id,
                    model_size=model_size,
                    language=None if chosen_lang == "auto" else chosen_lang,
                    vad_filter=vad_enabled,
                    metadata_dir=metadata_dir,
                    repo_root=home,
                )
            save_transcript(result, transcript_path)
            st.session_state["ml_active_transcript_path"] = str(transcript_path)
            st.session_state["ml_active_audio_path"] = str(_audio_path)
            st.success(
                f"Transcribed {len(result['segments'])} segment(s) in "
                f"{result['processing_time_seconds']}s (detected: {result['language_detected']})."
            )
        except (UnsupportedLanguageError, HashMismatchError, FileNotFoundError) as err:
            st.error(str(err))
        except Exception as err:
            st.error(f"Transcription failed ({err.__class__.__name__}): {err}")

    # Resolve active transcript if already saved for this audio
    active_path_str = st.session_state.get("ml_active_transcript_path")
    active_transcript_path = Path(active_path_str) if active_path_str else transcript_path
    if not active_transcript_path.is_file():
        info("Run transcription above to generate and review segments for this recording.")
        return

    transcript_data = load_transcript(active_transcript_path)
    ev_id = transcript_data.get("evidence_id", evidence_id_key)
    transcript_id = f"T_{ev_id}"
    detected_lang = transcript_data.get("language_detected") or "unknown"
    lang_prob = transcript_data.get("language_probability")

    # Language-detection provenance banner & low-confidence warning
    show(
        f"<div class='ss-meta'><b>{esc(transcript_data.get('audio_file', ''))}</b> · "
        f"Evidence <code>{esc(ev_id)}</code> · Transcript <code>{esc(transcript_id)}</code> · "
        f"SHA-256 <code>{esc(str(transcript_data.get('audio_sha256', ''))[:16])}…</code><br>"
        f"Recording-level detected language: <code>{esc(detected_lang)}</code>"
        + (f" (probability {lang_prob:.2f})" if isinstance(lang_prob, (int, float)) else "")
        + f" · Model: <code>{esc(transcript_data.get('model', ''))}</code> "
        f"({esc(transcript_data.get('device', 'cpu'))} {esc(transcript_data.get('compute_type', 'int8'))})</div>"
    )
    if isinstance(lang_prob, (int, float)) and lang_prob < 0.75:
        st.warning(
            f"Low recording-level language detection probability ({lang_prob:.2f} for '{detected_lang}'). "
            "For mixed-language or code-switched speech, review every segment carefully or re-run with a manual language override."
        )

    # 3. Separate translation controls
    st.subheader("3. Separate Offline Translation (Investigator Assistance Only)")
    info(
        "Translations are stored separately and never overwrite the original transcript. "
        "Offline audio-to-English quality varies by language and lacks reference-based validation for most samples; "
        "every translation requires human review. Event extraction receives only human-reviewed original-language text "
        "through modules/transcription/adapter.py."
    )

    tc1, tc2, tc3 = st.columns([2, 2, 1], vertical_alignment="bottom")
    target_lang = tc1.selectbox(
        "Target translation language",
        list(TRANSLATION_TARGET_LANGUAGES),
        format_func=language_label,
        key="ml_target_lang",
    )
    engines_available = available_offline_engines(
        source_language=detected_lang if detected_lang != "unknown" else None,
        target_language=target_lang,
    )
    engine_choices = ["faster-whisper-en", "argostranslate"] if target_lang == "en" else ["argostranslate"]
    selected_engine = tc2.selectbox(
        "Offline translation engine",
        engine_choices,
        help="Offline engines only. External AI APIs are never called.",
        key="ml_translation_engine",
    )
    translate_btn = tc3.button("Generate translation", key="ml_run_translate")

    if not engines_available:
        st.caption(
            f"No local offline text translation pack detected for '{detected_lang}' -> '{target_lang}'. "
            "Attempting translation will display an explicit error rather than fabricating text."
        )

    translation_path = translations_dir / f"translation_{ev_id}_{target_lang}.json"
    if translate_btn:
        try:
            if selected_engine == "faster-whisper-en":
                audio_for_en = Path(st.session_state.get("ml_active_audio_path") or selected["path"])
                with st.spinner("Translating verified audio to English via Faster-Whisper (CPU int8)…"):
                    tr_doc = translate_audio_to_english(
                        audio_for_en,
                        evidence_id=ev_id,
                        expected_sha256=transcript_data["audio_sha256"],
                        source_language=None if chosen_lang == "auto" else chosen_lang,
                        model_size=model_size,
                        vad_filter=vad_enabled,
                    )
            else:
                tr_doc = translate_transcript_segments(
                    transcript_data,
                    target_language=target_lang,
                    source_language=detected_lang,
                    engine_name=selected_engine,
                )
            save_translations(tr_doc, translation_path)
            st.success(f"Saved {len(tr_doc['translations'])} pending translation record(s) to {translation_path.name}.")
        except (TranslationUnavailableError, UnsupportedTranslationTargetError, UnsupportedLanguageError, HashMismatchError) as err:
            st.error(str(err))
        except Exception as err:
            st.error(f"Translation failed ({err.__class__.__name__}): {err}")

    translation_doc: dict[str, Any] | None = (
        load_translations(translation_path) if translation_path.is_file() else None
    )
    tr_by_segment: dict[str, dict[str, Any]] = {
        t["segment_id"]: t for t in (translation_doc or {}).get("translations", [])
    }

    # 4. Side-by-side original & translated transcript display with separate review controls
    st.subheader("4. Side-by-Side Transcript & Translation Review")
    segments = transcript_data.get("segments", [])
    if not segments:
        empty("No transcript segments", "The recording produced no segments.")
        return

    for seg in segments:
        seg_id = seg["segment_id"]
        tr_item = tr_by_segment.get(seg_id)
        seg_status = seg.get("review_status", "pending")
        seg_label, seg_kind = STATUS_BADGE.get(seg_status, (seg_status, "neutral"))

        with st.container(border=True):
            st.markdown(f"**{seg_id}** · `{seg['start']}s – {seg['end']}s`")
            left, right = st.columns(2, gap="medium")

            with left:
                show(f"<b>Original Transcript</b> {badge(seg_label, seg_kind)}")
                st.caption(f"Raw ASR (immutable): {seg['raw_text']}")
                edited_orig = st.text_area(
                    "Reviewed original text (display_text)",
                    value=seg.get("display_text") or seg["raw_text"],
                    key=f"orig_txt_{ev_id}_{seg_id}",
                    height=80,
                )
                b1, b2 = st.columns(2)
                if b1.button("Accept raw text", key=f"orig_acc_{ev_id}_{seg_id}"):
                    apply_segment_review(transcript_data, seg_id, seg["raw_text"])
                    save_transcript(transcript_data, active_transcript_path)
                    st.rerun()
                if b2.button("Save reviewed text", key=f"orig_save_{ev_id}_{seg_id}", type="primary"):
                    try:
                        apply_segment_review(transcript_data, seg_id, edited_orig)
                        save_transcript(transcript_data, active_transcript_path)
                        st.rerun()
                    except ValueError as err:
                        st.error(str(err))

            with right:
                if tr_item is None:
                    st.caption(
                        f"No translation generated yet for target '{target_lang}'. "
                        "Use Section 3 above to generate an offline translation."
                    )
                else:
                    tr_id = tr_item["translation_id"]
                    tr_status = tr_item.get("review_status", "pending")
                    tr_label, tr_kind = STATUS_BADGE.get(tr_status, (tr_status, "neutral"))
                    show(
                        f"<b>Translation ({esc(tr_item['target_language'])})</b> "
                        + badge(tr_label, tr_kind)
                        + f"<br><span class='ss-info'>Engine: {esc(tr_item['translation_engine'])} · "
                        f"ID: {esc(tr_id)}</span>"
                    )
                    st.caption(f"Machine translation: {tr_item['translated_text']}")
                    edited_tr = st.text_area(
                        "Reviewed translation",
                        value=tr_item.get("reviewed_translation") or tr_item["translated_text"],
                        key=f"tr_txt_{ev_id}_{tr_id}_{target_lang}",
                        height=80,
                    )
                    tr_note = st.text_input(
                        "Translation review note (required to reject)",
                        value=tr_item.get("reviewer_note") or "",
                        key=f"tr_note_{ev_id}_{tr_id}_{target_lang}",
                    )
                    tb1, tb2, tb3 = st.columns(3)
                    if tb1.button("Accept", key=f"tr_acc_{ev_id}_{tr_id}_{target_lang}"):
                        apply_translation_review(translation_doc, tr_id, "accept", note=tr_note)
                        save_translations(translation_doc, translation_path)
                        st.rerun()
                    if tb2.button("Save edit", key=f"tr_edit_{ev_id}_{tr_id}_{target_lang}"):
                        try:
                            apply_translation_review(
                                translation_doc, tr_id, "edit", edited_text=edited_tr, note=tr_note
                            )
                            save_translations(translation_doc, translation_path)
                            st.rerun()
                        except ValueError as err:
                            st.error(str(err))
                    if tb3.button("Reject", key=f"tr_rej_{ev_id}_{tr_id}_{target_lang}"):
                        try:
                            apply_translation_review(translation_doc, tr_id, "reject", note=tr_note)
                            save_translations(translation_doc, translation_path)
                            st.rerun()
                        except ValueError as err:
                            st.error(str(err))

    # 5. Extraction adapter readiness gate (original reviewed text ONLY)
    st.subheader("5. Extraction Adapter Gate (Original Reviewed Text Only)")
    if st.button("Validate for Event Extraction", key="ml_check_extraction"):
        try:
            extraction_payload = to_extraction_format(transcript_data)
            st.success(
                f"Ready for event extraction: {len(extraction_payload['transcripts'][0]['segments'])} "
                "human-reviewed original-language segment(s) validated. Translated text is excluded."
            )
            with st.expander("Preview extraction-ready payload (read-only)"):
                st.code(json.dumps(extraction_payload, ensure_ascii=False, indent=2), language="json")
        except (TranscriptReviewError, ValueError) as err:
            st.error(f"Blocked from event extraction: {err}")
