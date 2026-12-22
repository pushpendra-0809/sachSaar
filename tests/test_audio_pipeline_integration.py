"""Integration tests for sequential audio transcription -> review -> extraction.

Uses tiny generated synthetic WAV clips only (no personal recordings, no model
downloads, no live external API calls).
"""

from __future__ import annotations

import json
import math
import struct
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace

from modules.ingestion import HashMismatchError, ingest_evidence
from modules.transcription import (
    TranscriptReviewError,
    compute_audio_chunks,
    get_wav_duration,
    is_low_confidence_segment,
    run_audio_to_events_pipeline,
    transcribe_audio_bounded,
)


def _write_synthetic_wav(path: Path, duration_s: float = 2.0, sample_rate: int = 8000) -> None:
    """Create a small synthetic mono PCM WAV sine-wave clip."""
    num_frames = int(duration_s * sample_rate)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        frames = bytearray()
        for i in range(num_frames):
            sample = int(8000 * math.sin(2.0 * math.pi * 440.0 * i / sample_rate))
            frames.extend(struct.pack("<h", sample))
        handle.writeframes(bytes(frames))


class _FakeWhisperModel:
    def __init__(self, event_log: list[str] | None = None, low_conf: bool = False) -> None:
        self._log = event_log
        self._low_conf = low_conf

    def transcribe(self, path: str, **kwargs):
        if self._log is not None:
            self._log.append("whisper_transcribe_call")
        seg = SimpleNamespace(
            start=0.25,
            end=1.5,
            text="Maine 12 March 2026 ko Rahul ko 5000 rupees bhej diye.",
            avg_logprob=-1.45 if self._low_conf else -0.25,
            no_speech_prob=0.1,
        )
        info = SimpleNamespace(language="hi", language_probability=0.95)
        return [seg], info


class _FakeLLMProvider:
    provider_name = "ollama"
    model_name = "llama3.2:3b"

    def __init__(self, event_log: list[str], evidence_id: str) -> None:
        self._log = event_log
        self._evidence_id = evidence_id

    def generate(self, prompt: str) -> str:
        self._log.append("llm_generate_call")
        return json.dumps(
            {
                "schema_version": "1.0",
                "events": [
                    {
                        "event_id": "tmp",
                        "event_type": "Payment",
                        "description": "Speaker sent 5000 rupees to Rahul",
                        "actors": ["Speaker", "Rahul"],
                        "location": None,
                        "event_date": "2026-03-12T00:00:00",
                        "date_precision": "exact",
                        "confidence": 0.9,
                        "source": {
                            "evidence_id": self._evidence_id,
                            "transcript_id": f"T_{self._evidence_id}",
                            "segment_id": "SEG_001",
                            "quote": "Maine 12 March 2026 ko Rahul ko 5000 rupees bhej diye.",
                            "start_time": 0.25,
                            "end_time": 1.5,
                        },
                        "review_status": "pending",
                    }
                ],
            }
        )


class TestAudioPipelineIntegration(unittest.TestCase):
    def test_long_audio_chunk_boundaries(self) -> None:
        chunks = compute_audio_chunks(650.0, chunk_seconds=300.0)
        self.assertEqual(
            [(c.start_time, c.end_time) for c in chunks],
            [(0.0, 300.0), (300.0, 600.0), (600.0, 650.0)],
        )
        with self.assertRaises(ValueError):
            compute_audio_chunks(0.0, chunk_seconds=300.0)

    def test_low_confidence_marked_for_human_review(self) -> None:
        uncertain, reason = is_low_confidence_segment(-1.3, 0.2, "hello")
        self.assertTrue(uncertain)
        self.assertIn("avg_logprob", reason)

        empty_flag, empty_reason = is_low_confidence_segment(-0.1, 0.05, "   ")
        self.assertTrue(empty_flag)
        self.assertIn("empty", empty_reason)

        ok, _ = is_low_confidence_segment(-0.2, 0.1, "5000 rupees bhej diye")
        self.assertFalse(ok)

    def test_audio_loading_sha256_and_tamper_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src = base / "incoming.wav"
            _write_synthetic_wav(src, duration_s=1.5)
            meta = ingest_evidence(
                src,
                originals_dir=base / "data" / "originals",
                processed_dir=base / "data" / "processed",
                metadata_dir=base / "data" / "metadata",
                evidence_id="EV-AUDIO-001",
                repo_root=base,
            )
            audio_path = base / meta.storage_path
            self.assertAlmostEqual(get_wav_duration(audio_path), 1.5, places=2)

            result = transcribe_audio_bounded(
                audio_path,
                evidence_id=meta.evidence_id,
                expected_sha256=meta.sha256,
                model_size="small",
                chunk_seconds=1.0,
                model_factory=lambda **kw: _FakeWhisperModel(low_conf=True),
            )
            self.assertEqual(result["chunk_count"], 2)
            self.assertEqual(len(result["segments"]), 2)
            seg0, seg1 = result["segments"]
            self.assertEqual(seg0["evidence_id"], "EV-AUDIO-001")
            self.assertEqual(seg0["transcript_id"], "T_EV-AUDIO-001")
            self.assertEqual(seg0["segment_id"], "SEG_001")
            self.assertEqual(seg0["start_time"], 0.25)
            self.assertEqual(seg0["end_time"], 1.0)
            self.assertTrue(seg0["needs_review"])
            self.assertEqual(seg1["start_time"], 1.25)
            self.assertEqual(seg1["end_time"], 1.5)

            # Tampered hash must be rejected
            with self.assertRaises(HashMismatchError):
                transcribe_audio_bounded(
                    audio_path,
                    evidence_id=meta.evidence_id,
                    expected_sha256="0" * 64,
                    model_factory=lambda **kw: _FakeWhisperModel(),
                )

    def test_end_to_end_sequential_whisper_then_llm_with_review_gate(self) -> None:
        call_log: list[str] = []
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src = base / "call_synth.wav"
            _write_synthetic_wav(src, duration_s=2.0)
            meta = ingest_evidence(
                src,
                originals_dir=base / "data" / "originals",
                processed_dir=base / "data" / "processed",
                metadata_dir=base / "data" / "metadata",
                evidence_id="EV-AUDIO-E2E",
                repo_root=base,
            )

            # Without review callback: extraction is NOT executed.
            unreviewed = run_audio_to_events_pipeline(
                meta.evidence_id,
                metadata_dir=base / "data" / "metadata",
                repo_root=base,
                provider=_FakeLLMProvider(call_log, meta.evidence_id),
                model_factory=lambda **kw: _FakeWhisperModel(event_log=call_log),
            )
            self.assertIsNone(unreviewed.extraction)
            self.assertEqual(unreviewed.execution_order, ["whisper_start", "whisper_end"])

            # Unreviewed segments passed directly to review callback must fail gate.
            with self.assertRaises(TranscriptReviewError):
                run_audio_to_events_pipeline(
                    meta.evidence_id,
                    metadata_dir=base / "data" / "metadata",
                    repo_root=base,
                    provider=_FakeLLMProvider(call_log, meta.evidence_id),
                    review_callback=lambda t: t,
                    model_factory=lambda **kw: _FakeWhisperModel(),
                )

            # Full sequential pipeline with human-reviewed display_text.
            call_log.clear()

            def _approve_segments(transcript: dict) -> dict:
                for seg in transcript["segments"]:
                    seg["display_text"] = seg["raw_text"]
                    seg["review_status"] = "reviewed"
                return transcript

            res = run_audio_to_events_pipeline(
                meta.evidence_id,
                metadata_dir=base / "data" / "metadata",
                repo_root=base,
                provider=_FakeLLMProvider(call_log, meta.evidence_id),
                review_callback=_approve_segments,
                model_factory=lambda **kw: _FakeWhisperModel(event_log=call_log),
            )

            self.assertEqual(
                res.execution_order,
                ["whisper_start", "whisper_end", "llm_start", "llm_end"],
            )
            self.assertEqual(call_log, ["whisper_transcribe_call", "llm_generate_call"])
            assert res.extraction is not None
            self.assertEqual(len(res.extraction.document.events), 1)
            ev = res.extraction.document.events[0]
            self.assertEqual(ev.source.evidence_id, "EV-AUDIO-E2E")
            self.assertEqual(ev.source.transcript_id, "T_EV-AUDIO-E2E")
            self.assertEqual(ev.source.segment_id, "SEG_001")
            self.assertEqual(ev.source.start_time, 0.25)
            self.assertEqual(ev.source.end_time, 1.5)
            self.assertEqual(ev.review_status, "pending")
            self.assertEqual(res.extraction.records[0].amount, 5000)


if __name__ == "__main__":
    unittest.main()
