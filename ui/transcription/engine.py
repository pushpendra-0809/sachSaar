"""Speech-to-text behind one interface, with a cache keyed by the audio's SHA-256.

Lookup order for each recording:
  1. cached ASR output for this exact file (cache/asr/<sha256>__<engine>__<model>.json)
  2. a live run, only if SACHSAAR_ASR_LIVE=true and the engine is installed
  3. the hand-written reference transcript, only for a bundled SYNTHETIC recording with the
     same hash; labelled "reference_transcript" everywhere so it is never mistaken for ASR
  4. nothing: the recording is listed as not transcribed

Whisper does not give a calibrated confidence. Each segment keeps its raw signals
(avg_logprob, no_speech_prob, compression_ratio); segments.py turns them into an
uncertain / not-uncertain marker, never into a percentage.
"""
from __future__ import annotations

import json
import math
import time
import wave
from functools import lru_cache
from pathlib import Path
from typing import Optional

from ui.config import Settings
from ui.contracts.schemas import Transcript, TranscriptSegment
from ui.ingestion.store import sha256_file


class TranscriptionUnavailable(RuntimeError):
    pass


def wav_duration(path: Path) -> Optional[float]:
    try:
        with wave.open(str(path)) as w:
            return w.getnframes() / float(w.getframerate())
    except (wave.Error, EOFError, OSError):
        return None


def cache_path(settings: Settings, sha256: str, engine: str, model: str) -> Path:
    safe_model = model.replace("/", "-")
    return settings.asr_dir / f"{sha256}__{engine}__{safe_model}.json"


def _load_cached(settings: Settings, sha256: str) -> Optional[Transcript]:
    folder = settings.asr_dir
    preferred = cache_path(settings, sha256, settings.asr_engine, settings.asr_model)
    if settings.asr_live:
        candidates = [preferred]
    else:
        candidates = [preferred] + sorted(p for p in folder.glob(f"{sha256}__*.json") if p != preferred)
    for p in candidates:
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            data["cached"] = True
            return Transcript.model_validate(data)
    return None


@lru_cache(maxsize=4)
def _reference_index(synthetic_dir: str) -> dict[str, Path]:
    index: dict[str, Path] = {}
    for ref in Path(synthetic_dir).glob("*/reference/*.json"):
        try:
            audio_name = json.loads(ref.read_text(encoding="utf-8"))["audio_file"]
        except (json.JSONDecodeError, KeyError):
            continue
        audio = ref.parent.parent / audio_name
        if audio.exists():
            index[sha256_file(audio)] = ref
    return index


def reference_transcript(settings: Settings, sha256: str, display_name: str) -> Optional[Transcript]:
    ref = _reference_index(str(settings.synthetic_dir)).get(sha256)
    if ref is None:
        return None
    data = json.loads(ref.read_text(encoding="utf-8"))
    segs = [TranscriptSegment(index=i, start=s["start"], end=s["end"], text=s["text"], speaker=s.get("speaker"))
            for i, s in enumerate(data["segments"], start=1)]
    return Transcript(audio_file=display_name, audio_sha256=sha256, kind="reference_transcript",
                      engine="human", model="reference", cached=True, segments=segs)


def engine_available(engine: str) -> bool:
    try:
        if engine == "faster-whisper":
            import faster_whisper  # noqa: F401
        elif engine == "indic-conformer":
            import onnx_asr  # noqa: F401
            import onnxruntime  # noqa: F401
        elif engine == "whisper":
            import whisper  # noqa: F401
        else:
            return False
    except (ImportError, OSError):
        return False
    return True


def _clamp_span(start: float, end: float, max_duration: Optional[float]) -> tuple[float, float]:
    s = round(max(0.0, start), 2)
    e = round(max(end, s), 2)
    if max_duration is not None and max_duration > 0:
        cap = math.floor(max_duration * 100) / 100
        e = min(e, cap)
        s = min(s, e)
    return s, e


def transcribe_live(path: Path, sha256: str, display_name: str, engine: str, model_name: str,
                    language: Optional[str], settings: Settings) -> Transcript:
    if not engine_available(engine):
        raise TranscriptionUnavailable(f"{engine} is not installed")
    t0 = time.time()
    segs: list[TranscriptSegment] = []
    detected = None
    file_dur = wav_duration(path)
    duration = file_dur
    if engine == "indic-conformer":
        from modules.transcription.indic_conformer import transcribe_audio

        res = transcribe_audio(path, model_name=model_name)
        duration = file_dur or res["duration"]
        for i, s in enumerate(res["segments"], start=1):
            st_s, en_s = _clamp_span(s["start"], s["end"], duration)
            segs.append(TranscriptSegment(index=i, start=st_s, end=en_s, text=s["text"]))
        detected = res["language"]
    elif engine == "faster-whisper":
        from modules.transcription.fast_model import beam_size, get_model

        model, _device, _compute = get_model(model_name)  # loaded once, GPU when available
        # Never drop quiet forensic audio segments via aggressive VAD filtering.
        segments, info = model.transcribe(
            str(path),
            language=language,
            beam_size=beam_size(),
            vad_filter=False,
            condition_on_previous_text=False,
        )
        duration = file_dur or info.duration
        for i, s in enumerate(segments, start=1):
            st_s, en_s = _clamp_span(s.start, s.end, duration)
            segs.append(TranscriptSegment(index=i, start=st_s, end=en_s,
                                          text=s.text.strip(), avg_logprob=round(s.avg_logprob, 3),
                                          no_speech_prob=round(s.no_speech_prob, 3),
                                          compression_ratio=round(s.compression_ratio, 2)))
        detected = info.language
    else:
        import whisper

        model = whisper.load_model(model_name)
        result = model.transcribe(str(path), language=language, fp16=False)
        for i, s in enumerate(result["segments"], start=1):
            st_s, en_s = _clamp_span(s["start"], s["end"], duration)
            segs.append(TranscriptSegment(index=i, start=st_s, end=en_s,
                                          text=s["text"].strip(), avg_logprob=round(s["avg_logprob"], 3),
                                          no_speech_prob=round(s["no_speech_prob"], 3),
                                          compression_ratio=round(s["compression_ratio"], 2)))
        detected = result.get("language")
    transcript = Transcript(audio_file=display_name, audio_sha256=sha256, kind="asr", engine=engine,
                            model=model_name, language_detected=detected, seconds_taken=round(time.time() - t0, 1),
                            audio_seconds=round(duration, 1) if duration else None, segments=segs)
    out = cache_path(settings, sha256, engine, model_name)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(transcript.model_dump_json(indent=2), encoding="utf-8")
    return transcript


def get_transcript(path: Path, sha256: str, display_name: str, settings: Settings,
                   log: list[str]) -> Optional[Transcript]:
    cached = _load_cached(settings, sha256)
    if cached is not None:
        log.append(f"{display_name}: ASR transcript from cache ({cached.engine} {cached.model}), precomputed")
        return cached
    if settings.asr_live:
        try:
            t = transcribe_live(path, sha256, display_name, settings.asr_engine, settings.asr_model,
                                settings.asr_language, settings)
            log.append(f"{display_name}: transcribed live with {t.engine} {t.model} in {t.seconds_taken}s")
            return t
        except TranscriptionUnavailable as err:
            log.append(f"{display_name}: live ASR unavailable ({err})")
        except Exception as err:  # model download or decode failure must not stop the case
            log.append(f"{display_name}: live ASR failed ({err.__class__.__name__}: {err})")
    ref = reference_transcript(settings, sha256, display_name)
    if ref is not None:
        log.append(f"{display_name}: no ASR output; using the hand-written REFERENCE transcript (synthetic)")
        return ref
    log.append(f"{display_name}: not transcribed (no cache, live ASR off or unavailable)")
    return None
