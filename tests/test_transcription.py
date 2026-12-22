"""Unit and integration tests for SachSaar transcription, review, and chunking."""

from __future__ import annotations

import json
import struct
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from modules.extraction.event_extraction import extract_events, extract_segments
from modules.ingestion import HashMismatchError, compute_sha256, ingest_evidence
from modules.transcription import (
    TranscriptReviewError,
    apply_segment_review,
    load_transcript,
    save_transcript,
    to_extraction_format,
    transcribe_audio,
)


def _write_synthetic_wav(
    path: Path,
    duration_seconds: float,
    sample_rate: int = 16000,
) -> Path:
    """Create a synthetic mono 16-bit PCM WAV file for testing."""
    num_frames = int(round(duration_seconds * sample_rate))
    # Low-amplitude deterministic synthetic waveform (no real audio)
    frame_block = struct.pack("<h", 0) * min(num_frames, sample_rate)
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        remaining = num_frames
        while remaining > 0:
            batch = min(remaining, sample_rate)
            if batch == sample_rate:
                wav_file.writeframes(frame_block)
            else:
                wav_file.writeframes(struct.pack("<h", 0) * batch)
            remaining -= batch
    return path


def _ingest_synthetic_audio(
    tmp_path: Path,
    filename: str = "synthetic_call.wav",
    duration_seconds: float = 4.0,
    evidence_id: str = "EV-SYNTH0001",
):
    incoming = tmp_path / "incoming" / filename
    incoming.parent.mkdir(parents=True, exist_ok=True)
    _write_synthetic_wav(incoming, duration_seconds=duration_seconds)

    originals_dir = tmp_path / "data" / "originals"
    processed_dir = tmp_path / "data" / "processed"
    metadata_dir = tmp_path / "data" / "metadata"

    metadata = ingest_evidence(
        incoming,
        originals_dir=originals_dir,
        processed_dir=processed_dir,
        metadata_dir=metadata_dir,
        evidence_id=evidence_id,
        repo_root=tmp_path,
    )
    return metadata, originals_dir / filename, metadata_dir


def _fake_segment(start: float, end: float, text: str) -> SimpleNamespace:
    return SimpleNamespace(
        start=start,
        end=end,
        text=text,
        avg_logprob=-0.25,
        no_speech_prob=0.05,
    )


def _fake_info(duration: float, language: str = "hi") -> SimpleNamespace:
    return SimpleNamespace(
        language=language,
        language_probability=0.99,
        duration=duration,
    )


def test_transcribe_verifies_sha256_and_preserves_original(tmp_path, monkeypatch):
    metadata, stored_audio, metadata_dir = _ingest_synthetic_audio(
        tmp_path,
        duration_seconds=4.0,
    )
    original_bytes = stored_audio.read_bytes()
    original_hash = compute_sha256(stored_audio)

    # Run from a completely different working directory to verify CWD independence
    other_dir = tmp_path / "other_cwd"
    other_dir.mkdir()
    monkeypatch.chdir(other_dir)

    fake_model = mock.MagicMock()
    fake_model.transcribe.return_value = (
        [
            _fake_segment(0.2, 2.1, "  नमस्ते टीम, मीटिंग कल है।  "),
            _fake_segment(2.1, 3.8, "Please check flight details."),
        ],
        _fake_info(duration=4.0, language="hi"),
    )

    with mock.patch(
        "modules.transcription.transcribe.WhisperModel",
        return_value=fake_model,
    ) as model_cls:
        result = transcribe_audio(
            metadata.evidence_id,
            model_size="small",
            metadata_dir=metadata_dir,
            repo_root=tmp_path,
        )

    model_cls.assert_called_once_with("small", device="cpu", compute_type="int8")
    assert stored_audio.read_bytes() == original_bytes
    assert compute_sha256(stored_audio) == original_hash

    assert result["evidence_id"] == metadata.evidence_id
    assert result["audio_file"] == metadata.original_filename
    assert result["audio_sha256"] == original_hash
    assert result["language_detected"] == "hi"
    assert result["duration_seconds"] == 4.0
    assert result["device"] == "cpu"
    assert result["compute_type"] == "int8"

    assert len(result["segments"]) == 2
    assert result["segments"][0]["segment_id"] == "SEG_001"
    assert result["segments"][0]["start"] == 0.2
    assert result["segments"][0]["end"] == 2.1
    assert result["segments"][0]["raw_text"] == "नमस्ते टीम, मीटिंग कल है।"
    assert result["segments"][0]["display_text"] is None
    assert result["segments"][0]["review_status"] == "pending"


def test_transcribe_rejects_sha256_mismatch_before_model_load(tmp_path):
    metadata, stored_audio, metadata_dir = _ingest_synthetic_audio(
        tmp_path,
        evidence_id="EV-TAMPER01",
    )

    # Simulate tampering with stored evidence after ingestion
    stored_audio.write_bytes(stored_audio.read_bytes() + b"tampered")

    with mock.patch("modules.transcription.transcribe.WhisperModel") as model_cls:
        with pytest.raises(HashMismatchError):
            transcribe_audio(
                metadata.evidence_id,
                metadata_dir=metadata_dir,
                repo_root=tmp_path,
            )

    model_cls.assert_not_called()


def test_review_preserves_raw_text_and_gates_extraction(tmp_path):
    transcript = {
        "evidence_id": "EV-REVIEW01",
        "audio_file": "synthetic_call.wav",
        "audio_sha256": "a" * 64,
        "segments": [
            {
                "segment_id": "SEG_001",
                "start": 0.5,
                "end": 3.5,
                "raw_text": "तुम्हरी प्लाई 26 धिसमबर को है।",
                "display_text": None,
                "review_status": "pending",
            },
            {
                "segment_id": "SEG_002",
                "start": 3.5,
                "end": 6.0,
                "raw_text": "होटल बुकिंग कनफरम है।",
                "display_text": None,
                "review_status": "pending",
            },
        ],
    }

    # Unreviewed transcript cannot enter extraction
    with pytest.raises(TranscriptReviewError):
        to_extraction_format(transcript)

    # Partial review still rejected
    apply_segment_review(
        transcript,
        "SEG_001",
        "तुम्हारी flight 26 December को है।",
    )
    assert transcript["segments"][0]["raw_text"] == "तुम्हरी प्लाई 26 धिसमबर को है।"
    assert transcript["segments"][0]["display_text"] == "तुम्हारी flight 26 December को है।"
    assert transcript["segments"][0]["review_status"] == "reviewed"

    with pytest.raises(TranscriptReviewError):
        to_extraction_format(transcript)

    # Complete review and verify atomic disk round-trip
    apply_segment_review(transcript, "SEG_002", "Hotel booking confirmed है।")
    transcript_path = tmp_path / "data" / "processed" / "transcript_EV-REVIEW01.json"
    save_transcript(transcript, transcript_path)
    reloaded = load_transcript(transcript_path)

    adapted = to_extraction_format(reloaded)
    segments = extract_segments(adapted)
    assert len(segments) == 2
    assert segments[0]["evidence_id"] == "EV-REVIEW01"
    assert segments[0]["text"] == "तुम्हारी flight 26 December को है।"
    assert segments[1]["text"] == "Hotel booking confirmed है।"

    def mock_llm_call(_prompt: str) -> str:
        return json.dumps(
            {
                "schema_version": "1.0",
                "events": [
                    {
                        "event_id": "PLACEHOLDER",
                        "event_type": "booking",
                        "description": "Hotel booking confirmed.",
                        "actors": [],
                        "location": None,
                        "event_date": None,
                        "date_precision": "unknown",
                        "confidence": 0.85,
                        "source": {
                            "evidence_id": "EV-REVIEW01",
                            "transcript_id": "T_EV-REVIEW01",
                            "segment_id": "SEG_002",
                            "quote": "Hotel booking confirmed है।",
                            "start_time": 3.5,
                            "end_time": 6.0,
                        },
                        "review_status": "pending",
                    }
                ],
            },
            ensure_ascii=False,
        )

    events_doc = extract_events(adapted, mock_llm_call)
    assert len(events_doc.events) == 1
    assert events_doc.events[0].source.evidence_id == "EV-REVIEW01"
    assert events_doc.events[0].source.start_time == 3.5
    assert events_doc.events[0].source.end_time == 6.0


def test_long_audio_chunking_timestamp_continuity_and_no_duplicates(tmp_path):
    metadata, stored_audio, metadata_dir = _ingest_synthetic_audio(
        tmp_path,
        filename="long_synthetic.wav",
        duration_seconds=25.0,
        evidence_id="EV-LONG0001",
    )
    original_hash = compute_sha256(stored_audio)

    seen_chunk_lengths: list[int] = []
    chunk_outputs = [
        [_fake_segment(0.0, 4.0, "Chunk 0 first"), _fake_segment(6.0, 10.0, "Chunk 0 edge")],
        [_fake_segment(0.0, 5.0, "Chunk 1 edge"), _fake_segment(5.0, 10.0, "Chunk 1 second")],
        [_fake_segment(0.0, 4.5, "Chunk 2 final")],
    ]

    def fake_transcribe(audio_input, **_kwargs):
        idx = len(seen_chunk_lengths)
        seen_chunk_lengths.append(len(audio_input))
        return chunk_outputs[idx], _fake_info(duration=len(audio_input) / 16000.0)

    fake_model = mock.MagicMock()
    fake_model.transcribe.side_effect = fake_transcribe

    checkpoint_path = tmp_path / "data" / "processed" / "checkpoints" / "EV-LONG0001.checkpoint.json"

    with mock.patch("modules.transcription.transcribe.WhisperModel", return_value=fake_model):
        result = transcribe_audio(
            metadata.evidence_id,
            metadata_dir=metadata_dir,
            repo_root=tmp_path,
            chunk_duration_seconds=10.0,
            checkpoint_path=checkpoint_path,
        )

    # Exact 16 kHz sample split: 10s + 10s + 5s = 25s (no missing or duplicated audio frames)
    assert seen_chunk_lengths == [160000, 160000, 80000]
    assert result["duration_seconds"] == 25.0
    assert result["audio_sha256"] == original_hash
    assert compute_sha256(stored_audio) == original_hash
    assert not checkpoint_path.exists()

    segments = result["segments"]
    assert [s["segment_id"] for s in segments] == [
        "SEG_001",
        "SEG_002",
        "SEG_003",
        "SEG_004",
        "SEG_005",
    ]
    assert [(s["start"], s["end"]) for s in segments] == [
        (0.0, 4.0),
        (6.0, 10.0),
        (10.0, 15.0),
        (15.0, 20.0),
        (20.0, 24.5),
    ]
    assert [s["raw_text"] for s in segments] == [
        "Chunk 0 first",
        "Chunk 0 edge",
        "Chunk 1 edge",
        "Chunk 1 second",
        "Chunk 2 final",
    ]


def test_long_audio_checkpoint_recovery_after_chunk_failure(tmp_path):
    metadata, _stored_audio, metadata_dir = _ingest_synthetic_audio(
        tmp_path,
        filename="recoverable_long.wav",
        duration_seconds=25.0,
        evidence_id="EV-RECOV001",
    )
    checkpoint_path = tmp_path / "data" / "processed" / "checkpoints" / "EV-RECOV001.checkpoint.json"

    # First run: chunk 0 succeeds, chunk 1 fails
    first_run_calls = 0

    def failing_transcribe(_audio_input, **_kwargs):
        nonlocal first_run_calls
        call_idx = first_run_calls
        first_run_calls += 1
        if call_idx == 0:
            return [_fake_segment(1.0, 5.0, "Chunk 0 persisted")], _fake_info(10.0)
        raise RuntimeError("Simulated mid-file failure on chunk 1")

    failing_model = mock.MagicMock()
    failing_model.transcribe.side_effect = failing_transcribe

    with mock.patch("modules.transcription.transcribe.WhisperModel", return_value=failing_model):
        with pytest.raises(RuntimeError, match="chunk 1"):
            transcribe_audio(
                metadata.evidence_id,
                metadata_dir=metadata_dir,
                repo_root=tmp_path,
                chunk_duration_seconds=10.0,
                checkpoint_path=checkpoint_path,
                max_chunk_retries=0,
            )

    assert checkpoint_path.is_file()
    saved_cp = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    assert "0" in saved_cp["completed_chunks"]
    assert "1" in saved_cp["failed_chunks"]

    # Second run: resumes from checkpoint, skipping chunk 0 and completing chunks 1 & 2
    resumed_calls = 0

    def resuming_transcribe(_audio_input, **_kwargs):
        nonlocal resumed_calls
        resumed_calls += 1
        if resumed_calls == 1:
            return [_fake_segment(1.0, 5.0, "Chunk 1 recovered")], _fake_info(10.0)
        return [_fake_segment(1.0, 4.0, "Chunk 2 finished")], _fake_info(5.0)

    resuming_model = mock.MagicMock()
    resuming_model.transcribe.side_effect = resuming_transcribe

    with mock.patch("modules.transcription.transcribe.WhisperModel", return_value=resuming_model):
        result = transcribe_audio(
            metadata.evidence_id,
            metadata_dir=metadata_dir,
            repo_root=tmp_path,
            chunk_duration_seconds=10.0,
            checkpoint_path=checkpoint_path,
            resume=True,
        )

    assert resumed_calls == 2  # Chunk 0 was skipped via checkpoint
    assert not checkpoint_path.exists()
    assert [(s["segment_id"], s["start"], s["end"], s["raw_text"]) for s in result["segments"]] == [
        ("SEG_001", 1.0, 5.0, "Chunk 0 persisted"),
        ("SEG_002", 11.0, 15.0, "Chunk 1 recovered"),
        ("SEG_003", 21.0, 24.0, "Chunk 2 finished"),
    ]


def test_long_audio_stale_checkpoint_ignored_on_hash_mismatch(tmp_path):
    metadata, _stored_audio, metadata_dir = _ingest_synthetic_audio(
        tmp_path,
        filename="stale_cp.wav",
        duration_seconds=25.0,
        evidence_id="EV-STALE001",
    )
    checkpoint_path = tmp_path / "data" / "processed" / "checkpoints" / "EV-STALE001.checkpoint.json"
    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    checkpoint_path.write_text(
        json.dumps(
            {
                "evidence_id": metadata.evidence_id,
                "audio_sha256": "0" * 64,  # Mismatched hash
                "model": "small",
                "language": "hi",
                "chunk_duration_seconds": 10.0,
                "completed_chunks": {"0": {"segments": [{"raw_text": "STALE"}]}},
                "failed_chunks": {},
            }
        ),
        encoding="utf-8",
    )

    calls = 0

    def fresh_transcribe(_audio_input, **_kwargs):
        nonlocal calls
        calls += 1
        return [_fake_segment(0.5, 2.0, f"Fresh {calls}")], _fake_info(10.0)

    fresh_model = mock.MagicMock()
    fresh_model.transcribe.side_effect = fresh_transcribe

    with mock.patch("modules.transcription.transcribe.WhisperModel", return_value=fresh_model):
        result = transcribe_audio(
            metadata.evidence_id,
            metadata_dir=metadata_dir,
            repo_root=tmp_path,
            chunk_duration_seconds=10.0,
            checkpoint_path=checkpoint_path,
            resume=True,
        )

    assert calls == 3  # All 3 chunks re-transcribed; stale checkpoint ignored
    assert [s["raw_text"] for s in result["segments"]] == ["Fresh 1", "Fresh 2", "Fresh 3"]


def test_default_vad_filter_is_false(tmp_path):
    metadata, _stored_audio, metadata_dir = _ingest_synthetic_audio(
        tmp_path,
        filename="vad_default.wav",
        duration_seconds=4.0,
        evidence_id="EV-VADDEF01",
    )

    fake_model = mock.MagicMock()
    fake_model.transcribe.return_value = (
        [_fake_segment(0.1, 2.0, "Quiet speech preserved")],
        _fake_info(duration=4.0),
    )

    with mock.patch("modules.transcription.transcribe.WhisperModel", return_value=fake_model):
        transcribe_audio(
            metadata.evidence_id,
            metadata_dir=metadata_dir,
            repo_root=tmp_path,
        )

    fake_model.transcribe.assert_called_once()
    assert fake_model.transcribe.call_args.kwargs["vad_filter"] is False

    from modules.transcription.transcribe import _parse_args

    with mock.patch("sys.argv", ["transcribe.py"]):
        args = _parse_args()
    assert args.vad_filter is False


@pytest.mark.parametrize("vad_flag", [True, False])
def test_explicit_vad_filter_passed_to_whisper_single_and_chunked(tmp_path, vad_flag):
    # Single-pass verification
    meta_short, _audio_short, meta_dir = _ingest_synthetic_audio(
        tmp_path,
        filename=f"vad_short_{vad_flag}.wav",
        duration_seconds=4.0,
        evidence_id=f"EV-VADS-{int(vad_flag)}",
    )
    fake_model_short = mock.MagicMock()
    fake_model_short.transcribe.return_value = (
        [_fake_segment(0.2, 2.0, "Short clip")],
        _fake_info(duration=4.0),
    )
    with mock.patch("modules.transcription.transcribe.WhisperModel", return_value=fake_model_short):
        transcribe_audio(
            meta_short.evidence_id,
            vad_filter=vad_flag,
            metadata_dir=meta_dir,
            repo_root=tmp_path,
        )
    assert fake_model_short.transcribe.call_args.kwargs["vad_filter"] is vad_flag

    # Chunked verification
    meta_long, _audio_long, meta_dir_long = _ingest_synthetic_audio(
        tmp_path / "long",
        filename=f"vad_long_{vad_flag}.wav",
        duration_seconds=25.0,
        evidence_id=f"EV-VADL-{int(vad_flag)}",
    )
    seen_vad_flags: list[bool] = []

    def fake_chunk_transcribe(_audio_input, **kwargs):
        seen_vad_flags.append(kwargs["vad_filter"])
        return [_fake_segment(0.5, 2.0, "Chunk text")], _fake_info(10.0)

    fake_model_long = mock.MagicMock()
    fake_model_long.transcribe.side_effect = fake_chunk_transcribe
    with mock.patch("modules.transcription.transcribe.WhisperModel", return_value=fake_model_long):
        transcribe_audio(
            meta_long.evidence_id,
            vad_filter=vad_flag,
            metadata_dir=meta_dir_long,
            repo_root=tmp_path / "long",
            chunk_duration_seconds=10.0,
        )
    assert seen_vad_flags == [vad_flag, vad_flag, vad_flag]


def test_non_boolean_vad_filter_is_rejected(tmp_path):
    metadata, _stored_audio, metadata_dir = _ingest_synthetic_audio(
        tmp_path,
        filename="vad_invalid.wav",
        duration_seconds=4.0,
        evidence_id="EV-VADBAD01",
    )
    with pytest.raises(TypeError, match="vad_filter"):
        transcribe_audio(
            metadata.evidence_id,
            vad_filter="false",  # type: ignore[arg-type]
            metadata_dir=metadata_dir,
            repo_root=tmp_path,
        )
