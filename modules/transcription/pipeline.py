"""Sequential audio transcription -> review gate -> event extraction pipeline.

Integrates existing SachSaar modules without duplicating their logic:
  - ``modules/ingestion/``: metadata lookup and SHA-256 verification (read-only originals)
  - ``modules/transcription/adapter.py``: human-review gate before extraction
  - ``modules/extraction/multi_model.py``: provider-agnostic validated event extraction

GPU safety invariant:
  Whisper transcription always finishes and releases its model reference before
  any Ollama/LLM extraction call begins. Whisper and Ollama never run
  concurrently on GPU.
"""

from __future__ import annotations

import gc
import math
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from modules.extraction.multi_model import ExtractionRunResult, run_configured_extraction
from modules.extraction.providers import ExtractionProvider
from modules.ingestion.hashing import verify_sha256
from modules.ingestion.metadata import REPO_ROOT, load_evidence_metadata
from modules.transcription.adapter import to_extraction_format

DEFAULT_MODEL_SIZE = "small"
DEFAULT_CHUNK_SECONDS = 300.0
LOW_LOGPROB_THRESHOLD = -1.0
HIGH_NO_SPEECH_THRESHOLD = 0.6


@dataclass(frozen=True)
class AudioChunk:
    """Bounded time interval for processing long audio recordings."""

    index: int
    start_time: float
    end_time: float


@dataclass
class AudioPipelineResult:
    """Combined output of sequential transcription and validated event extraction."""

    evidence_id: str
    transcript_id: str
    audio_sha256: str
    transcript: dict[str, Any]
    extraction: ExtractionRunResult | None = None
    execution_order: list[str] = field(default_factory=list)
    whisper_seconds: float = 0.0
    extraction_seconds: float = 0.0


def get_wav_duration(audio_path: str | Path) -> float:
    """Read WAV duration from header only (does not load full audio into RAM)."""
    path = Path(audio_path)
    with wave.open(str(path), "rb") as handle:
        frame_rate = handle.getframerate()
        if frame_rate <= 0:
            raise ValueError(f"Invalid WAV sample rate in {path}")
        return handle.getnframes() / float(frame_rate)


def compute_audio_chunks(
    duration_seconds: float,
    chunk_seconds: float = DEFAULT_CHUNK_SECONDS,
) -> list[AudioChunk]:
    """Split a recording duration into bounded non-overlapping intervals."""
    if not math.isfinite(duration_seconds) or duration_seconds <= 0:
        raise ValueError("duration_seconds must be a positive finite number.")
    if not math.isfinite(chunk_seconds) or chunk_seconds <= 0:
        raise ValueError("chunk_seconds must be a positive finite number.")

    chunks: list[AudioChunk] = []
    cursor = 0.0
    idx = 0
    while cursor < duration_seconds:
        end = min(cursor + chunk_seconds, duration_seconds)
        chunks.append(
            AudioChunk(
                index=idx,
                start_time=round(cursor, 2),
                end_time=round(end, 2),
            )
        )
        cursor = end
        idx += 1
    return chunks


def is_low_confidence_segment(
    avg_logprob: float | None,
    no_speech_prob: float | None,
    text: str,
) -> tuple[bool, str]:
    """Determine whether a transcribed segment must be flagged for human review."""
    reasons: list[str] = []
    if not (text or "").strip():
        reasons.append("empty transcript text")
    if avg_logprob is not None and avg_logprob < LOW_LOGPROB_THRESHOLD:
        reasons.append(f"avg_logprob {avg_logprob} < {LOW_LOGPROB_THRESHOLD}")
    if no_speech_prob is not None and no_speech_prob > HIGH_NO_SPEECH_THRESHOLD:
        reasons.append(f"no_speech_prob {no_speech_prob} > {HIGH_NO_SPEECH_THRESHOLD}")
    return bool(reasons), "; ".join(reasons)


def _clamp_segment_times(
    start: float,
    end: float,
    chunk: AudioChunk,
) -> tuple[float, float]:
    """Clamp segment offsets strictly inside its chunk bounds without inventing times."""
    s = max(chunk.start_time, round(chunk.start_time + max(0.0, start), 2))
    e = min(chunk.end_time, round(chunk.start_time + max(start, end, 0.0), 2))
    if e < s:
        e = s
    return s, e


def transcribe_audio_bounded(
    audio_path: str | Path,
    *,
    evidence_id: str,
    expected_sha256: str,
    model_size: str = DEFAULT_MODEL_SIZE,
    device: str = "cpu",
    compute_type: str = "int8",
    language: str | None = None,
    vad_filter: bool = False,
    chunk_seconds: float = DEFAULT_CHUNK_SECONDS,
    local_files_only: bool = True,
    model_factory: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Verify SHA-256 and transcribe an audio file in bounded sequential chunks.

    - Supports Hindi (``"hi"``), English (``"en"``), and Hinglish (``None`` auto-detect).
    - Defaults to ``cpu`` + ``int8`` and ``local_files_only=True`` so large models
      are never silently downloaded.
    - Releases the Whisper model instance before returning so subsequent Ollama/LLM
      calls never share GPU VRAM with Whisper.
    """
    if model_size not in {"tiny", "base", "small", "medium", "large-v3"}:
        raise ValueError(f"Unsupported Whisper model_size '{model_size}'.")

    path = Path(audio_path)
    if not path.is_file():
        raise FileNotFoundError(f"Audio evidence file not found: {path}")

    verified_hash = verify_sha256(path, expected_sha256)
    duration = get_wav_duration(path)
    chunks = compute_audio_chunks(duration, chunk_seconds=chunk_seconds)

    if model_factory is None:
        from faster_whisper import WhisperModel

        model = WhisperModel(
            model_size,
            device=device,
            compute_type=compute_type,
            local_files_only=local_files_only,
        )
    else:
        model = model_factory(
            model_size=model_size,
            device=device,
            compute_type=compute_type,
            local_files_only=local_files_only,
        )

    transcript_id = f"T_{evidence_id}"
    segments_out: list[dict[str, Any]] = []
    detected_language: str | None = None

    try:
        for chunk in chunks:
            raw_segments, info = model.transcribe(
                str(path),
                language=language,
                task="transcribe",
                beam_size=5,
                vad_filter=vad_filter,
                clip_timestamps=[chunk.start_time, chunk.end_time],
            )
            if detected_language is None and info is not None:
                detected_language = getattr(info, "language", None)

            for raw in raw_segments:
                text = (getattr(raw, "text", "") or "").strip()
                avg_lp = getattr(raw, "avg_logprob", None)
                no_speech = getattr(raw, "no_speech_prob", None)
                start_t, end_t = _clamp_segment_times(
                    float(getattr(raw, "start", 0.0)),
                    float(getattr(raw, "end", 0.0)),
                    chunk,
                )
                uncertain, reason = is_low_confidence_segment(avg_lp, no_speech, text)
                seg_id = f"SEG_{len(segments_out) + 1:03d}"
                segments_out.append(
                    {
                        "evidence_id": evidence_id,
                        "transcript_id": transcript_id,
                        "segment_id": seg_id,
                        "text": text,
                        "raw_text": text,
                        "display_text": None,
                        "start": start_t,
                        "end": end_t,
                        "start_time": start_t,
                        "end_time": end_t,
                        "avg_logprob": round(float(avg_lp), 4) if avg_lp is not None else None,
                        "no_speech_prob": round(float(no_speech), 4) if no_speech is not None else None,
                        "needs_review": uncertain,
                        "review_reason": reason or None,
                        "review_status": "pending",
                    }
                )
    finally:
        # Release Whisper before returning so GPU VRAM is free for any LLM step.
        del model
        gc.collect()

    return {
        "evidence_id": evidence_id,
        "transcript_id": transcript_id,
        "audio_file": path.name,
        "audio_sha256": verified_hash,
        "language_detected": detected_language,
        "duration_seconds": round(duration, 2),
        "model": model_size,
        "device": device,
        "compute_type": compute_type,
        "vad_filter": vad_filter,
        "chunk_count": len(chunks),
        "segments": segments_out,
    }


def run_audio_to_events_pipeline(
    evidence_id: str,
    *,
    metadata_dir: str | Path | None = None,
    repo_root: str | Path = REPO_ROOT,
    provider: ExtractionProvider | None = None,
    secondary_provider: ExtractionProvider | None = None,
    extraction_mode: str = "single",
    review_callback: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    model_size: str = DEFAULT_MODEL_SIZE,
    device: str = "cpu",
    compute_type: str = "int8",
    language: str | None = None,
    vad_filter: bool = False,
    chunk_seconds: float = DEFAULT_CHUNK_SECONDS,
    local_files_only: bool = True,
    model_factory: Callable[..., Any] | None = None,
) -> AudioPipelineResult:
    """Run SHA-256 verification -> Whisper -> review gate -> LLM extraction sequentially.

    If ``review_callback`` is not provided, extraction is skipped and the
    unreviewed transcript is returned so unreviewed ASR text is never sent
    downstream without human confirmation.
    """
    if metadata_dir is not None:
        meta = load_evidence_metadata(evidence_id, metadata_dir=metadata_dir)
    else:
        meta = load_evidence_metadata(evidence_id)

    audio_path = (Path(repo_root) / meta.storage_path).resolve()
    order: list[str] = []

    t_w0 = time.perf_counter()
    order.append("whisper_start")
    transcript = transcribe_audio_bounded(
        audio_path,
        evidence_id=meta.evidence_id,
        expected_sha256=meta.sha256,
        model_size=model_size,
        device=device,
        compute_type=compute_type,
        language=language,
        vad_filter=vad_filter,
        chunk_seconds=chunk_seconds,
        local_files_only=local_files_only,
        model_factory=model_factory,
    )
    order.append("whisper_end")
    whisper_elapsed = time.perf_counter() - t_w0

    if review_callback is None:
        return AudioPipelineResult(
            evidence_id=meta.evidence_id,
            transcript_id=transcript["transcript_id"],
            audio_sha256=transcript["audio_sha256"],
            transcript=transcript,
            extraction=None,
            execution_order=order,
            whisper_seconds=round(whisper_elapsed, 4),
        )

    reviewed_transcript = review_callback(transcript)
    extraction_input = to_extraction_format(reviewed_transcript)

    t_e0 = time.perf_counter()
    order.append("llm_start")
    extraction_result = run_configured_extraction(
        extraction_input,
        primary=provider,
        secondary=secondary_provider,
        mode=extraction_mode,
    )
    order.append("llm_end")
    extraction_elapsed = time.perf_counter() - t_e0

    return AudioPipelineResult(
        evidence_id=meta.evidence_id,
        transcript_id=transcript["transcript_id"],
        audio_sha256=transcript["audio_sha256"],
        transcript=reviewed_transcript,
        extraction=extraction_result,
        execution_order=order,
        whisper_seconds=round(whisper_elapsed, 4),
        extraction_seconds=round(extraction_elapsed, 4),
    )
