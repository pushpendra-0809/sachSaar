"""Local audio transcription and human review screen."""

from __future__ import annotations

import json
import tempfile
import zlib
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
    VALIDATION_STATUS_LABELS,
    TranscriptReviewError,
    UnsupportedLanguageError,
    apply_segment_review,
    language_label,
    load_transcript,
    save_transcript,
    to_extraction_format,
    transcribe_audio,
)
from modules.transcription.word_list import read_list, suggest
from ui.config import get_settings
from ui.db import repo
from ui.demo import is_demo
from ui.screens.components import badge, empty, esc, info, page_header, show
from ui.screens.state import current_case_id

COMMON_WORDS = ("ओटीपी, यूपीआई, केवाईसी, एनीडेस्क, पासबुक, आधार कार्ड, पैन कार्ड, सिम कार्ड, क्रेडिट कार्ड, डेबिट कार्ड, "
                "डिजिटल अरेस्ट, प्राथमिकी, उप निरीक्षक, कूरियर")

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


def _case_words() -> list[str]:
    """The word list of this case, shown for editing and kept on this computer."""
    file = get_settings().home / "multilingual" / "word_lists" / f"{current_case_id() or 'no_case'}.txt"
    kept = file.read_text(encoding="utf-8") if file.is_file() else COMMON_WORDS
    typed = st.text_area("Case word list: names, places and special words, with commas between them", value=kept, key=f"ml_words_{file.stem}", height=90,
                         help="Words that sound like these are suggested below. The transcript itself never changes by itself. "
                              "Leave out everyday words, because their endings change with the sentence.")
    if typed != kept:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(typed, encoding="utf-8")
    return read_list(typed)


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
        sub="Local AI4Bharat IndicConformer & Faster-Whisper transcription and human review",
    )

    originals, processed, metadata_dir, transcripts_dir, _translations_dir = _storage_dirs()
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
    c1, c2, c3, c4, c5 = st.columns([3, 1, 1, 1, 1], vertical_alignment="bottom")
    chosen_lang = c1.selectbox(
        "Source language",
        language_options,
        index=0,
        format_func=language_label,
        key="ml_src_lang",
    )
    model_size = c2.selectbox(
        "ASR model",
        ["indicconformer-hi", "large-v3-turbo", "medium", "small", "base", "tiny"],
        index=0,
        key="ml_model_size",
        help="indicconformer-hi uses AI4Bharat IndicConformer (ONNX GPU) for high-accuracy Hindi; "
             "large-v3-turbo/medium/small use Faster-Whisper.",
    )
    vad_enabled = c3.checkbox("Enable VAD filter", value=False, key="ml_vad_filter")
    speed = c4.selectbox("Speed", ["Fast", "Accurate"], index=0, key="ml_speed",
                         help="Fast uses greedy decoding (beam 1), roughly 2-3x quicker. "
                              "Accurate uses beam search (beam 5).")
    run_btn = c5.button("Transcribe audio", type="primary", key="ml_run_transcribe")

    if chosen_lang in SUPPORTED_LANGUAGES:
        spec = SUPPORTED_LANGUAGES[chosen_lang]
        status_label = VALIDATION_STATUS_LABELS.get(spec.validation_status, spec.validation_status)
        if not spec.whisper_supported:
            st.error(f"{spec.name} ({chosen_lang}) — {status_label}: {spec.notes}")
        elif spec.validation_status == "experimental":
            st.warning(
                f"{spec.name} ({chosen_lang}) — {status_label}: {spec.notes} "
                "Consider using Auto-detect alongside human review."
            )
        elif spec.validation_status == "not_audio_validated":
            st.info(f"{spec.name} ({chosen_lang}) — {status_label}: {spec.notes}")

    evidence_id_key = selected["evidence_id"] or selected["path"].stem
    transcript_path = transcripts_dir / f"transcript_{evidence_id_key}.json"

    if run_btn:
        try:
            ev_id, _audio_path, _sha = _ensure_ingested(selected)
            transcript_path = transcripts_dir / f"transcript_{ev_id}.json"
            with st.spinner("Verifying SHA-256 and transcribing locally…"):
                result = transcribe_audio(
                    ev_id,
                    model_size=model_size,
                    language=None if chosen_lang == "auto" else chosen_lang,
                    vad_filter=vad_enabled,
                    metadata_dir=metadata_dir,
                    repo_root=home,
                    beam_size=1 if speed == "Fast" else 5,
                )
            save_transcript(result, transcript_path)
            st.session_state["ml_active_transcript_path"] = str(transcript_path)
            st.session_state["ml_active_audio_path"] = str(_audio_path)
            st.success(
                f"Transcribed {len(result['segments'])} segment(s) in "
                f"{result['processing_time_seconds']}s on {result.get('device', 'cpu')} "
                f"({result.get('compute_type', '')}, beam {result.get('beam_size', '')}; "
                f"detected: {result['language_detected']})."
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

    # 3. Original transcript review (translations disabled)
    st.subheader("3. Transcript Review")
    segments = transcript_data.get("segments", [])
    if not segments:
        empty("No transcript segments", "The recording produced no segments.")
        return
    case_words = _case_words()

    for seg in segments:
        seg_id = seg["segment_id"]
        seg_status = seg.get("review_status", "pending")
        seg_label, seg_kind = STATUS_BADGE.get(seg_status, (seg_status, "neutral"))

        with st.container(border=True):
            st.markdown(f"**{seg_id}** · `{seg['start']}s – {seg['end']}s`")
            show(f"<b>Original Transcript</b> {badge(seg_label, seg_kind)}")
            st.caption(f"Raw ASR (immutable): {seg['raw_text']}")
            shown = seg.get("display_text") or seg["raw_text"]
            suggested, changes = suggest(shown, case_words)
            if changes:
                st.info("Word list suggests: " + "; ".join(f"{heard} → **{listed}**" for heard, listed in changes) + ". Listen before you use it.")
                if st.button("Use suggestion", key=f"orig_use_{ev_id}_{seg_id}"):
                    apply_segment_review(transcript_data, seg_id, suggested)
                    save_transcript(transcript_data, active_transcript_path)
                    st.rerun()
            edited_orig = st.text_area(
                "Reviewed original text (display_text)",
                value=shown,
                key=f"orig_txt_{ev_id}_{seg_id}_{zlib.crc32(shown.encode())}",  # new words get a new box, not the old words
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

    # 4. Extraction adapter readiness gate (original reviewed text ONLY)
    st.subheader("4. Extraction Adapter Gate (Original Reviewed Text Only)")
    if st.button("Validate for Event Extraction", key="ml_check_extraction"):
        try:
            extraction_payload = to_extraction_format(transcript_data)
            st.success(
                f"Ready for event extraction: {len(extraction_payload['transcripts'][0]['segments'])} "
                "human-reviewed original-language segment(s) validated."
            )
            with st.expander("Preview extraction-ready payload (read-only)"):
                st.code(json.dumps(extraction_payload, ensure_ascii=False, indent=2), language="json")
        except (TranscriptReviewError, ValueError) as err:
            st.error(f"Blocked from event extraction: {err}")
