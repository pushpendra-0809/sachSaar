"""Whisper for long recordings: one loaded model, a piece at a time.

It adds to transcribe.py and does not replace it. transcribe.py does one short ingested file on the CPU; this does
hours of sound from calls and videos. as_reviewable() writes the same JSON as transcribe.py, so review_transcript.py
and adapter.py work on both.
"""
from __future__ import annotations

import math
import os
import platform
import zlib
from typing import Optional

import numpy as np

DEFAULT_MODEL = "large-v3-turbo"  # far more accurate in Hindi than "small": docs/LARGE_CASES.md
DEFAULT_LANGUAGE = "hi"           # as transcribe.py; English sentences still come out in English
RATE = 16_000
WINDOW_S = 28                     # Whisper hears 30 s at a time
BATCH = 8
MISSED_S = 1.2                    # speech at least this long without words is listened to again
BEAM = 1                          # wider search was slower and no better on our test recording


def pick_device() -> tuple[str, str]:
    """The CPU, unless SACHSAAR_ASR_DEVICE=mps asks for the Mac's GPU.

    The GPU was about 1.6 times faster on an M2, but its support is experimental: in our tests it stopped with an error
    now and then, and once gave a different text for the same recording. The CPU gave the same text every time.
    """
    if os.getenv("SACHSAAR_ASR_DEVICE", "").strip().lower() == "mps" and platform.system() == "Darwin":
        return "mps", "float16"
    return "cpu", "int8"


class ModelMissing(RuntimeError):
    pass


class Transcriber:
    def __init__(self, model: Optional[str] = None, language: Optional[str] = None) -> None:
        self.model_name = model or os.getenv("SACHSAAR_ASR_MODEL") or DEFAULT_MODEL
        chosen = language if language is not None else os.getenv("SACHSAAR_ASR_LANGUAGE") or DEFAULT_LANGUAGE
        self.language = None if chosen in ("", "auto") else chosen
        self.device, self.compute = pick_device()
        self._model = self._spare = None
        self.fell_back = ""

    @property
    def settings(self) -> str:
        """Part of the cache key: work done with other settings is not reused."""
        return f"faster-whisper/{self.model_name}/{self.device}-{self.compute}/{self.language or 'auto'}/beam{BEAM}-batch{BATCH}-t0-words-again-4"

    @property
    def model(self):
        if self._model is None:
            from faster_whisper import WhisperModel, download_model

            try:
                here = download_model(self.model_name, local_files_only=True)  # evidence work never reaches for the internet
            except Exception as err:
                raise ModelMissing(f"the speech model {self.model_name} is not on this computer. Get it once with: python -c "
                                   f"\"from faster_whisper import download_model; download_model('{self.model_name}')\" and then resume") from err
            try:
                self._model = WhisperModel(here, device=self.device, compute_type=self.compute)
            except (ValueError, RuntimeError) as err:
                if self.device == "cpu":
                    raise
                self.fell_back = f"the GPU could not be used ({err}); the CPU was used instead"
                self.device, self.compute = "cpu", "int8"
                self._model = WhisperModel(here, device="cpu", compute_type="int8")
        return self._model

    def transcribe(self, audio: np.ndarray, stretches: list[tuple[int, int]]) -> dict:
        """{language, segments, unheard} for the given stretches of one piece. Times are seconds within the piece.

        Whisper sometimes stops before the end of a window, and the rest of what was said is gone without a sign. So
        speech with no words on it is listened to once more by itself. What still gives no words is returned as unheard.
        """
        if not stretches:
            return {"language": None, "segments": [], "unheard": []}
        first = self._words(audio, stretches)
        missed = without_words(audio, stretches, first["segments"])
        if missed:
            more = self._words(audio, missed)["segments"]
            first["segments"] = sorted(first["segments"] + more, key=lambda s: (s["start"], s["end"]))
            missed = without_words(audio, missed, first["segments"])
        return {**first, "unheard": missed}

    def _words(self, audio: np.ndarray, stretches: list[tuple[int, int]]) -> dict:
        tried = []
        for model, batch in ((self.model, BATCH), (self.model, 1), (None, BATCH)):
            try:
                found, language = self._listen(model or self._on_cpu(), batch, audio, stretches)
                break
            except (IndexError, RuntimeError, ValueError) as err:
                tried.append(f"{err.__class__.__name__}: {err}")
                if model is None or self.device == "cpu" and batch == 1:
                    raise
        if tried and "a piece was done again" not in self.fell_back:
            self.fell_back = (self.fell_back + "; " if self.fell_back else "") + f"a piece was done again in a safer way after the GPU failed ({tried[0]})"
        longest = len(audio) / RATE
        out = []
        for s in found:
            text = s.text.strip()
            if not text:
                continue
            words = getattr(s, "words", None)  # the first and last word say where the speech is; the segment itself can run on into silence
            start = min(max(0.0, words[0].start if words else s.start), longest)
            out.append({"start": round(start, 2), "end": round(min(max(words[-1].end if words else s.end, start), longest), 2), "text": text,
                        "avg_logprob": round(s.avg_logprob, 3), "no_speech_prob": round(s.no_speech_prob, 3),
                        "compression_ratio": repetition(text)})
        return {"language": language, "segments": out}

    def _on_cpu(self):
        if self._spare is None:
            from faster_whisper import WhisperModel, download_model
            self._spare = WhisperModel(download_model(self.model_name, local_files_only=True), device="cpu", compute_type="int8")
        return self._spare

    def _listen(self, model, batch: int, audio: np.ndarray, stretches: list[tuple[int, int]]) -> tuple[list, Optional[str]]:
        from faster_whisper import BatchedInferencePipeline

        # One pass, no second tries: the library retries text that compresses well, and Hindi always does, being three
        # bytes a letter. That made correct sentences up to six times slower. A doubtful segment is marked instead.
        found, info = BatchedInferencePipeline(model).transcribe(
            audio, language=self.language, multilingual=self.language is None, task="transcribe", beam_size=BEAM, temperature=0.0, batch_size=batch,
            vad_filter=False, without_timestamps=False, word_timestamps=True, clip_timestamps=[{"start": s / RATE, "end": e / RATE} for s, e in windows(audio, stretches)])
        return list(found), info.language


def windows(audio: np.ndarray, stretches: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """The stretches in windows Whisper can hear at once. A long one is cut at its quietest moment; nothing is dropped."""
    step, out = RATE // 5, []
    for start, end in stretches:
        while end - start > WINDOW_S * RATE:
            part = audio[start + WINDOW_S * RATE // 2:start + WINDOW_S * RATE]
            n = len(part) // step
            loud = np.square(part[:n * step]).reshape(n, step).mean(axis=1)
            cut = start + WINDOW_S * RATE // 2 + int(loud.argmin()) * step + step // 2
            out.append((start, cut))
            start = cut
        out.append((start, end))
    return out


def without_words(audio: np.ndarray, stretches: list[tuple[int, int]], segments: list[dict]) -> list[tuple[int, int]]:
    """Speech inside the stretches that no segment covers, in samples."""
    from modules.ingestion.readers.media import speech

    out = []
    for start, end in stretches:
        at = start
        for s, e in [*sorted((int(x["start"] * RATE), int(x["end"] * RATE)) for x in segments if x["end"] * RATE > start and x["start"] * RATE < end), (end, end)]:
            if s - at >= MISSED_S * RATE:
                out += [(at + a, at + b) for a, b in speech(audio[at:s])[0] if b - a >= MISSED_S * RATE]
            at = max(at, e)
    return out


def repetition(text: str) -> float:
    """How well the text compresses, one byte a letter in every script, so that Hindi and English can share one limit."""
    letters = bytes(ord(c) & 0xFF for c in text)
    return round(len(letters) / len(zlib.compress(letters)), 2) if letters else 0.0


def certainty(avg_logprob: Optional[float]) -> Optional[float]:
    """The model's own average token probability. Not a measured accuracy."""
    return None if avg_logprob is None else round(math.exp(min(0.0, avg_logprob)), 2)


def as_reviewable(evidence_id: str, name: str, sha256: str, seconds: float, model: str, device: str, compute: str,
                  language: Optional[str], segments: list[dict]) -> dict:
    """The JSON transcribe.py returns: raw text kept, display_text empty until a person has reviewed the segment."""
    return {
        "evidence_id": evidence_id, "audio_file": name, "audio_sha256": sha256, "language_detected": language,
        "duration_seconds": round(seconds, 2), "model": model, "device": device, "compute_type": compute,
        "segments": [{
            "segment_id": f"SEG_{n:03d}", "start": s["start"], "end": s["end"], "raw_text": s["text"], "display_text": None,
            "language": None, "avg_logprob": s["avg_logprob"], "no_speech_prob": s["no_speech_prob"], "review_status": "pending",
        } for n, s in enumerate(segments, start=1)]}
