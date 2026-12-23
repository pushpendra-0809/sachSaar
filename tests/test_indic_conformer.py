"""Unit tests for AI4Bharat IndicConformer ONNX module and UI engine wiring."""
from __future__ import annotations

from types import SimpleNamespace
from pathlib import Path

import numpy as np

from modules.transcription.indic_conformer import (
    DEFAULT_REPO,
    is_indic_model,
    resolve_repo,
    split_windows,
    tokens_to_segments,
)
from ui.transcription import engine


def test_model_alias_and_detection():
    assert is_indic_model("indicconformer-hi")
    assert is_indic_model("ai4bharat-hi")
    assert not is_indic_model("small")
    assert not is_indic_model("large-v3-turbo")
    assert resolve_repo("indicconformer-hi") == DEFAULT_REPO
    assert resolve_repo("indicconformer-ta").endswith("-ta-onnx")
    assert resolve_repo("org/custom-repo") == "org/custom-repo"


def test_split_windows_preserves_all_samples_and_cuts_at_silence_valley():
    sr = 16000
    # 30 seconds of tone with a silent pause at 18.0s - 19.0s
    audio = np.ones(30 * sr, dtype=np.float32) * 0.5
    audio[18 * sr : 19 * sr] = 0.0
    wins = split_windows(audio, sample_rate=sr, min_s=16.0, max_s=25.0)
    assert len(wins) == 2
    assert wins[0][0] == 0 and wins[-1][1] == len(audio)
    assert wins[0][1] == wins[1][0]
    cut_s = wins[0][1] / sr
    assert 17.9 <= cut_s <= 19.1  # cut landed cleanly inside the silence pause


def test_tokens_to_segments_groups_pauses_with_offset():
    res = SimpleNamespace(
        text="नमस्ते सर कैसे हैं",
        tokens=["▁नमस्ते", "▁सर", "▁कैसे", "▁हैं"],
        timestamps=[0.5, 0.9, 2.5, 2.9],  # 1.6s pause between सर and कैसे
    )
    segs = tokens_to_segments(res, offset_s=10.0, chunk_dur_s=5.0)
    assert len(segs) == 2
    assert segs[0]["text"] == "नमस्ते सर" and segs[0]["start"] == 10.5
    assert segs[1]["text"] == "कैसे हैं" and segs[1]["start"] == 12.5


def test_ui_engine_recognizes_indic_conformer(monkeypatch, tmp_path):
    assert isinstance(engine.engine_available("indic-conformer"), bool)

    fake_audio = tmp_path / "clip.wav"
    fake_audio.write_bytes(b"RIFF" + b"\0" * 40)

    def fake_transcribe(path: Path, model_name: str = "indicconformer-hi"):
        return {
            "device": "cuda",
            "compute_type": "onnx-fp32",
            "language": "hi",
            "duration": 5.0,
            "model_load_time_seconds": 0.1,
            "seconds_taken": 0.2,
            "segments": [{"start": 0.2, "end": 2.4, "text": "मैं दिल्ली में हूँ"}],
        }

    monkeypatch.setattr("modules.transcription.indic_conformer.transcribe_audio", fake_transcribe)
    monkeypatch.setattr(engine, "engine_available", lambda name: True)
    from dataclasses import replace
    from ui.config import get_settings

    s = replace(get_settings(), asr_dir=tmp_path)
    tr = engine.transcribe_live(fake_audio, "deadbeef", "clip.wav", "indic-conformer", "indicconformer-hi", "hi", s)
    assert tr.engine == "indic-conformer"
    assert tr.model == "indicconformer-hi"
    assert tr.language_detected == "hi"
    assert len(tr.segments) == 1 and tr.segments[0].text == "मैं दिल्ली में हूँ"
