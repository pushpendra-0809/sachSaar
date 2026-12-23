"""Local Hindi/Hinglish audio transcription with evidence provenance."""

from __future__ import annotations

import argparse
import gc
import json
import os
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import av
import numpy as np
from faster_whisper import WhisperModel

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from modules.ingestion.hashing import verify_sha256
from modules.transcription.fast_model import beam_size as _beam_size, get_model
from modules.ingestion.metadata import DEFAULT_METADATA_DIR, load_evidence_metadata
from modules.transcription.languages import (
    WHISPER_TRANSCRIPTION_LANGUAGES,
    validate_transcription_language,
)

MODEL_SIZE = "small"
DEFAULT_LANGUAGE = "hi"
DEFAULT_VAD_FILTER = False
DEFAULT_CHUNK_DURATION_SECONDS = 300.0  # 5 minutes; configurable (e.g., 300-600s)
WHISPER_SAMPLE_RATE = 16000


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


def _resolve_original_audio_path(storage_path: str, repo_root: Path) -> Path:
    """Resolve and validate that original evidence stays inside ``repo_root``."""
    root = repo_root.resolve()
    raw_path = Path(storage_path)
    resolved = raw_path.resolve() if raw_path.is_absolute() else (root / raw_path).resolve()

    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError(
            f"Evidence storage path '{storage_path}' resolves outside repository root '{root}'."
        ) from exc

    if not resolved.is_file():
        raise FileNotFoundError(f"Original evidence file not found: {resolved}")

    return resolved


def _probe_audio_duration(audio_path: Path) -> float | None:
    """Return audio duration in seconds from container metadata without full decode."""
    try:
        with av.open(str(audio_path), mode="r") as container:
            if container.duration is not None and av.time_base:
                duration = float(container.duration) / float(av.time_base)
                if duration > 0:
                    return duration
            if container.streams.audio:
                stream = container.streams.audio[0]
                if stream.duration is not None and stream.time_base is not None:
                    duration = float(stream.duration * stream.time_base)
                    if duration > 0:
                        return duration
    except Exception:
        return None
    return None


def _iter_valid_frames(frames: Iterator[Any]) -> Iterator[Any]:
    """Yield decoded PyAV frames while skipping corrupted frames."""
    iterator = iter(frames)
    while True:
        try:
            yield next(iterator)
        except StopIteration:
            break
        except av.error.InvalidDataError:
            continue


def _iter_audio_chunks(
    audio_path: Path,
    chunk_duration_seconds: float,
    sampling_rate: int = WHISPER_SAMPLE_RATE,
) -> Iterator[tuple[int, float, float, np.ndarray]]:
    """Stream-decode an audio file into sequential non-overlapping float32 chunks.

    Each yielded tuple is ``(chunk_index, start_seconds, end_seconds, audio_array)``.
    Original evidence is opened strictly read-only and never modified.
    """
    if chunk_duration_seconds <= 0:
        raise ValueError("chunk_duration_seconds must be positive.")

    chunk_samples = max(1, int(round(chunk_duration_seconds * sampling_rate)))
    chunk_bytes = chunk_samples * 2  # signed 16-bit mono PCM (2 bytes/sample)
    resampler = av.audio.resampler.AudioResampler(
        format="s16",
        layout="mono",
        rate=sampling_rate,
    )

    buffer = bytearray()
    emitted_samples = 0
    chunk_index = 0

    try:
        with av.open(str(audio_path), mode="r") as container:
            if not container.streams.audio:
                raise ValueError(f"No audio stream found in evidence file: {audio_path}")

            frames = _iter_valid_frames(container.decode(audio=0))
            for frame in frames:
                for resampled in resampler.resample(frame):
                    pcm_bytes = resampled.to_ndarray().reshape(-1).tobytes()
                    buffer.extend(pcm_bytes)
                    while len(buffer) >= chunk_bytes:
                        raw = bytes(buffer[:chunk_bytes])
                        del buffer[:chunk_bytes]
                        audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                        start_sec = emitted_samples / sampling_rate
                        emitted_samples += len(audio)
                        end_sec = emitted_samples / sampling_rate
                        yield chunk_index, start_sec, end_sec, audio
                        chunk_index += 1

            # Flush resampler buffers at end of stream
            for resampled in resampler.resample(None):
                pcm_bytes = resampled.to_ndarray().reshape(-1).tobytes()
                buffer.extend(pcm_bytes)
                while len(buffer) >= chunk_bytes:
                    raw = bytes(buffer[:chunk_bytes])
                    del buffer[:chunk_bytes]
                    audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                    start_sec = emitted_samples / sampling_rate
                    emitted_samples += len(audio)
                    end_sec = emitted_samples / sampling_rate
                    yield chunk_index, start_sec, end_sec, audio
                    chunk_index += 1

            # Emit trailing samples
            usable_bytes = len(buffer) - (len(buffer) % 2)
            if usable_bytes >= 2:
                raw = bytes(buffer[:usable_bytes])
                del buffer[:]
                audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                start_sec = emitted_samples / sampling_rate
                emitted_samples += len(audio)
                end_sec = emitted_samples / sampling_rate
                yield chunk_index, start_sec, end_sec, audio
    finally:
        del resampler
        gc.collect()


def _format_segment(
    segment: Any,
    *,
    offset_seconds: float = 0.0,
    max_end_seconds: float | None = None,
    segment_index: int,
) -> dict[str, Any] | None:
    """Convert a Faster-Whisper segment into SachSaar's transcript segment format."""
    raw_text = segment.text.strip()
    if not raw_text:
        return None

    raw_start = offset_seconds + max(0.0, float(segment.start))
    raw_end = offset_seconds + max(0.0, float(segment.end))

    if max_end_seconds is not None:
        raw_start = min(raw_start, max_end_seconds)
        raw_end = min(raw_end, max_end_seconds)

    start_val = max(0.0, round(raw_start, 2))
    end_val = max(start_val, round(raw_end, 2))

    return {
        "segment_id": f"SEG_{segment_index:03d}",
        "start": start_val,
        "end": end_val,
        "raw_text": raw_text,
        "display_text": None,
        "language": None,
        "avg_logprob": round(float(segment.avg_logprob), 4),
        "no_speech_prob": round(float(segment.no_speech_prob), 4),
        "review_status": "pending",
    }


def _load_matching_checkpoint(
    checkpoint_path: Path,
    *,
    evidence_id: str,
    audio_sha256: str,
    model_size: str,
    language: str | None,
    vad_filter: bool,
    chunk_duration_seconds: float,
) -> dict[str, Any] | None:
    """Load an existing checkpoint only if its provenance and config match."""
    if not checkpoint_path.is_file():
        return None
    try:
        data = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None

    if not isinstance(data, dict):
        return None

    expected_meta = {
        "evidence_id": evidence_id,
        "audio_sha256": audio_sha256,
        "model": model_size,
        "language": language,
        "vad_filter": vad_filter,
        "chunk_duration_seconds": float(chunk_duration_seconds),
    }
    for key, value in expected_meta.items():
        if data.get(key) != value:
            return None

    if not isinstance(data.get("completed_chunks"), dict):
        return None

    return data


def _transcribe_chunked(
    model: WhisperModel,
    audio_path: Path,
    *,
    evidence_id: str,
    verified_hash: str,
    model_size: str,
    language: str | None,
    vad_filter: bool,
    chunk_duration_seconds: float,
    checkpoint_path: Path,
    resume: bool,
    max_chunk_retries: int,
    beam: int = 5,
) -> tuple[list[dict[str, Any]], str | None, float, float]:
    """Transcribe long audio sequentially in bounded chunks with checkpoint recovery."""
    checkpoint: dict[str, Any] | None = None
    if resume:
        checkpoint = _load_matching_checkpoint(
            checkpoint_path,
            evidence_id=evidence_id,
            audio_sha256=verified_hash,
            model_size=model_size,
            language=language,
            vad_filter=vad_filter,
            chunk_duration_seconds=chunk_duration_seconds,
        )

    if checkpoint is None:
        checkpoint = {
            "evidence_id": evidence_id,
            "audio_sha256": verified_hash,
            "model": model_size,
            "language": language,
            "vad_filter": vad_filter,
            "chunk_duration_seconds": float(chunk_duration_seconds),
            "completed_chunks": {},
            "failed_chunks": {},
        }

    completed_chunks: dict[str, Any] = checkpoint["completed_chunks"]
    failed_chunks: dict[str, Any] = checkpoint.setdefault("failed_chunks", {})

    total_duration = 0.0
    total_chunk_count = 0

    for chunk_idx, chunk_start, chunk_end, chunk_audio in _iter_audio_chunks(
        audio_path,
        chunk_duration_seconds=chunk_duration_seconds,
    ):
        total_duration = max(total_duration, chunk_end)
        total_chunk_count += 1
        chunk_key = str(chunk_idx)

        if chunk_key in completed_chunks:
            continue

        last_exc: Exception | None = None
        chunk_segments: list[dict[str, Any]] = []
        chunk_lang: str | None = language
        chunk_lang_prob = 0.0

        for _attempt in range(max(0, max_chunk_retries) + 1):
            try:
                segments, info = model.transcribe(
                    chunk_audio,
                    language=language,
                    task="transcribe",
                    beam_size=beam,
                    vad_filter=vad_filter,
                )
                chunk_segments = []
                for seg in segments:
                    formatted = _format_segment(
                        seg,
                        offset_seconds=chunk_start,
                        max_end_seconds=chunk_end,
                        segment_index=len(chunk_segments) + 1,
                    )
                    if formatted is not None:
                        chunk_segments.append(formatted)
                chunk_lang = getattr(info, "language", language)
                chunk_lang_prob = round(float(getattr(info, "language_probability", 0.0)), 4)
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc

        if last_exc is not None:
            failed_chunks[chunk_key] = {
                "start_seconds": round(chunk_start, 2),
                "end_seconds": round(chunk_end, 2),
                "error": str(last_exc),
            }
            _atomic_write_json(checkpoint, checkpoint_path)
            raise RuntimeError(
                f"Transcription failed on chunk {chunk_idx} "
                f"({chunk_start:.2f}s-{chunk_end:.2f}s); progress saved to {checkpoint_path}"
            ) from last_exc

        failed_chunks.pop(chunk_key, None)
        completed_chunks[chunk_key] = {
            "start_seconds": round(chunk_start, 2),
            "end_seconds": round(chunk_end, 2),
            "language_detected": chunk_lang,
            "language_probability": chunk_lang_prob,
            "segments": chunk_segments,
        }
        _atomic_write_json(checkpoint, checkpoint_path)

    # Assemble all chunks in deterministic order and assign continuous SEG_xxx IDs
    merged_segments: list[dict[str, Any]] = []
    detected_language: str | None = language
    language_probs: list[float] = []
    prev_end = 0.0

    for chunk_idx in range(total_chunk_count):
        chunk_record = completed_chunks[str(chunk_idx)]
        if detected_language is None and chunk_record.get("language_detected"):
            detected_language = chunk_record["language_detected"]
        if chunk_record.get("language_probability") is not None:
            language_probs.append(float(chunk_record["language_probability"]))

        for seg in chunk_record.get("segments", []):
            seg_copy = dict(seg)
            # Guarantee non-overlapping monotonic boundaries across chunks
            seg_start = max(prev_end, float(seg_copy["start"]))
            seg_end = max(seg_start, float(seg_copy["end"]))
            seg_copy["start"] = round(seg_start, 2)
            seg_copy["end"] = round(seg_end, 2)
            seg_copy["segment_id"] = f"SEG_{len(merged_segments) + 1:03d}"
            prev_end = seg_copy["end"]
            merged_segments.append(seg_copy)

    avg_lang_prob = (
        round(sum(language_probs) / len(language_probs), 4)
        if language_probs
        else 0.0
    )

    if checkpoint_path.is_file():
        checkpoint_path.unlink()

    return merged_segments, detected_language, avg_lang_prob, round(total_duration, 2)


def transcribe_audio(
    evidence_id: str,
    model_size: str = MODEL_SIZE,
    *,
    language: str | None = DEFAULT_LANGUAGE,
    vad_filter: bool = DEFAULT_VAD_FILTER,
    metadata_dir: str | Path | None = None,
    repo_root: str | Path = REPO_ROOT,
    chunk_duration_seconds: float | None = DEFAULT_CHUNK_DURATION_SECONDS,
    checkpoint_path: str | Path | None = None,
    resume: bool = True,
    max_chunk_retries: int = 1,
    beam_size: int | None = None,
) -> dict[str, Any]:
    """
    Transcribe an ingested audio file after verifying its SHA-256 hash.

    Original evidence is read-only. This function returns data and does not
    overwrite existing transcript files.

    ``vad_filter`` defaults to ``False`` so quiet speech in evidence audio is
    not automatically filtered out. Callers may enable it explicitly.

    Audio shorter than or equal to ``chunk_duration_seconds`` is processed
    directly in a single pass. Longer audio is processed sequentially in
    bounded chunks with incremental checkpoint saving and recovery.
    """
    if not isinstance(vad_filter, bool):
        raise TypeError("vad_filter must be a boolean.")

    normalized_language = validate_transcription_language(language)

    root_path = Path(repo_root).resolve()
    resolved_metadata_dir = (
        Path(metadata_dir)
        if metadata_dir is not None
        else root_path / DEFAULT_METADATA_DIR
    )

    # 1. Load ingestion metadata
    metadata = load_evidence_metadata(evidence_id, metadata_dir=resolved_metadata_dir)

    # 2. Resolve original evidence path (read-only, contained within repo_root)
    audio_path = _resolve_original_audio_path(metadata.storage_path, root_path)

    # 3. Verify evidence integrity before any audio decoding or processing
    verified_hash = verify_sha256(
        audio_path,
        metadata.sha256,
    )

    print(f"Evidence verified: {evidence_id}")

    # 3b. AI4Bharat IndicConformer ONNX GPU path when requested by model_size
    from modules.transcription.indic_conformer import is_indic_model, transcribe_audio as _indic_transcribe

    if is_indic_model(model_size):
        res = _indic_transcribe(audio_path, model_name=model_size)
        transcript_segments = [
            {
                "segment_id": f"SEG_{i:03d}",
                "start": seg["start"],
                "end": seg["end"],
                "raw_text": seg["text"],
                "display_text": None,
                "language": None,
                "avg_logprob": None,
                "no_speech_prob": None,
                "review_status": "pending",
            }
            for i, seg in enumerate(res["segments"], start=1)
        ]
        return {
            "evidence_id": metadata.evidence_id,
            "audio_file": metadata.original_filename,
            "audio_sha256": verified_hash,
            "language_detected": res["language"],
            "language_probability": 1.0,
            "duration_seconds": res["duration"],
            "model": model_size,
            "device": res["device"],
            "compute_type": res["compute_type"],
            "beam_size": 1,
            "model_load_time_seconds": res["model_load_time_seconds"],
            "processing_time_seconds": res["seconds_taken"],
            "segments": transcript_segments,
        }

    # 4. Load Faster-Whisper once and reuse it (GPU float16 when available, else CPU int8 on all cores)
    load_start = time.time()

    model, device, compute_type = get_model(model_size, factory=WhisperModel)
    beam = _beam_size(beam_size)

    model_load_time = round(time.time() - load_start, 2)

    # 5. Transcribe audio locally (direct pass for short audio, chunked for long audio)
    start_time = time.time()
    use_chunking = False
    if chunk_duration_seconds is not None:
        if chunk_duration_seconds <= 0:
            raise ValueError("chunk_duration_seconds must be positive or None.")
        probed_duration = _probe_audio_duration(audio_path)
        if probed_duration is not None and probed_duration > chunk_duration_seconds:
            use_chunking = True

    if use_chunking and chunk_duration_seconds is not None:
        resolved_checkpoint = (
            Path(checkpoint_path)
            if checkpoint_path is not None
            else root_path
            / "data"
            / "processed"
            / "checkpoints"
            / f"{metadata.evidence_id}.checkpoint.json"
        )
        (
            transcript_segments,
            detected_language,
            language_probability,
            duration_seconds,
        ) = _transcribe_chunked(
            model,
            audio_path,
            evidence_id=metadata.evidence_id,
            verified_hash=verified_hash,
            model_size=model_size,
            language=normalized_language,
            vad_filter=vad_filter,
            chunk_duration_seconds=chunk_duration_seconds,
            checkpoint_path=resolved_checkpoint,
            resume=resume,
            max_chunk_retries=max_chunk_retries,
            beam=beam,
        )
    else:
        segments, info = model.transcribe(
            str(audio_path),
            language=normalized_language,
            task="transcribe",
            beam_size=beam,
            vad_filter=vad_filter,
        )

        transcript_segments = []
        for segment in segments:
            formatted = _format_segment(
                segment,
                segment_index=len(transcript_segments) + 1,
            )
            if formatted is not None:
                transcript_segments.append(formatted)

        detected_language = info.language
        language_probability = round(float(info.language_probability), 4)
        duration_seconds = round(float(info.duration), 2)

    processing_time = round(time.time() - start_time, 2)

    # 6. Return transcription result
    return {
        "evidence_id": metadata.evidence_id,
        "audio_file": metadata.original_filename,
        "audio_sha256": verified_hash,
        "language_detected": detected_language,
        "language_probability": language_probability,
        "duration_seconds": duration_seconds,
        "model": model_size,
        "device": device,
        "compute_type": compute_type,
        "beam_size": beam,
        "model_load_time_seconds": model_load_time,
        "processing_time_seconds": processing_time,
        "segments": transcript_segments,
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run local Hindi/Hinglish Faster-Whisper transcription with SHA-256 verification."
    )
    parser.add_argument(
        "--evidence-id",
        default="EV-40192C504634",
        help="Ingested evidence ID to transcribe (default: EV-40192C504634).",
    )
    parser.add_argument(
        "--model",
        default=MODEL_SIZE,
        help=f"Faster-Whisper model size (default: {MODEL_SIZE}).",
    )
    parser.add_argument(
        "--language",
        default=DEFAULT_LANGUAGE,
        help=(
            "ISO 639-1 language code or 'auto' for automatic detection "
            f"(default: {DEFAULT_LANGUAGE}; supported Indian/English: "
            f"{', '.join(WHISPER_TRANSCRIPTION_LANGUAGES)})."
        ),
    )
    parser.add_argument(
        "--vad-filter",
        action="store_true",
        default=DEFAULT_VAD_FILTER,
        help="Enable Silero VAD filtering (default: disabled to preserve quiet speech).",
    )
    parser.add_argument(
        "--chunk-seconds",
        type=float,
        default=DEFAULT_CHUNK_DURATION_SECONDS,
        help=(
            "Chunk duration in seconds for long audio (default: 300.0; "
            "pass 0 to disable chunking)."
        ),
    )
    parser.add_argument(
        "--no-resume",
        action="store_true",
        help="Ignore any saved chunk checkpoint and transcribe from scratch.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output transcript JSON path (default: data/processed/transcript_<evidence_id>.json).",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Allow overwriting an existing output transcript file.",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = _parse_args()
    selected_language = None if args.language.lower() == "auto" else args.language
    chunk_seconds = None if args.chunk_seconds == 0 else args.chunk_seconds

    output_path = (
        args.output
        if args.output is not None
        else REPO_ROOT / "data" / "processed" / f"transcript_{args.evidence_id}.json"
    )

    if output_path.exists() and not args.overwrite:
        raise FileExistsError(
            f"Refusing to overwrite existing transcript: {output_path}. "
            "Pass --overwrite or specify a new --output path."
        )

    result = transcribe_audio(
        args.evidence_id,
        model_size=args.model,
        language=selected_language,
        vad_filter=args.vad_filter,
        chunk_duration_seconds=chunk_seconds,
        resume=not args.no_resume,
    )

    _atomic_write_json(result, output_path)

    print("\nTranscription completed!")
    print(f"Segments: {len(result['segments'])}")
    print(f"Processing time: {result['processing_time_seconds']} seconds")
    print(f"Output: {output_path}")
