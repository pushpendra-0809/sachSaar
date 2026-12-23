"""GPU-accelerated AI4Bharat IndicConformer ASR via onnx-asr + ONNX Runtime CUDA.

Runs AI4Bharat's IndicConformer ONNX export (`ai4bharat/indicconformer_stt_hi_hybrid_ctc_rnnt_large`)
locally on CUDA GPU (with safe CPU fallback), zero PyTorch dependency, silence-valley window
splitting (never drops quiet speech or slices words at hard boundaries), and exact token-derived
segment timestamps for forensic source linking.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

from modules.transcription.fast_model import _register_cuda_dlls

log = logging.getLogger(__name__)

SAMPLE_RATE = 16000
MIN_WINDOW_SECONDS = 3.5
MAX_WINDOW_SECONDS = 7.0  # the model loses words in longer parts
VALLEY_FRAME_MS = 200
VALLEY_HOP_MS = 100
PAUSE_SPLIT_SECONDS = 0.80
MAX_SEGMENT_SECONDS = 12.0

DEFAULT_REPO = "OpenVoiceOS-Model-Exports/ai4bharat-indicconformer-hi-onnx"
MODEL_ALIASES: dict[str, str] = {
    "": DEFAULT_REPO,
    "indicconformer": DEFAULT_REPO,
    "indicconformer-hi": DEFAULT_REPO,
    "indic-conformer": DEFAULT_REPO,
    "ai4bharat-hi": DEFAULT_REPO,
    "hi": DEFAULT_REPO,
    "indicconformer-ta": "OpenVoiceOS-Model-Exports/ai4bharat-indicconformer-ta-onnx",
    "indicconformer-te": "OpenVoiceOS-Model-Exports/ai4bharat-indicconformer-te-onnx",
    "indicconformer-bn": "OpenVoiceOS-Model-Exports/ai4bharat-indicconformer-bn-onnx",
    "indicconformer-gu": "OpenVoiceOS-Model-Exports/ai4bharat-indicconformer-gu-onnx",
    "indicconformer-kn": "OpenVoiceOS-Model-Exports/ai4bharat-indicconformer-kn-onnx",
    "indicconformer-ml": "OpenVoiceOS-Model-Exports/ai4bharat-indicconformer-ml-onnx",
}
MODEL_FILES = ["config.json", "vocab.txt", "model.onnx", "model.onnx_data"]

_lock = threading.Lock()


def is_indic_model(model_name: str) -> bool:
    key = (model_name or "").strip().lower()
    return (
        key in MODEL_ALIASES and key != ""
    ) or "indicconformer" in key or "indic-conformer" in key or "ai4bharat" in key


def _preload_ort_cuda_dlls() -> None:
    """Ensure CUDA 12 + cuDNN 9 DLLs are registered and preloaded for ONNX Runtime GPU."""
    _register_cuda_dlls()
    if os.name != "nt":
        return
    import ctypes

    extra_cuda = os.getenv("SACHSAAR_CUDA_DIR", "").strip()
    search_roots = [extra_cuda] if extra_cuda else []
    import site

    search_roots.extend([*site.getsitepackages(), site.getusersitepackages()])

    dlls = (
        ("cuda_runtime", "cudart64_12.dll"),
        ("cufft", "cufft64_11.dll"),
        ("cublas", "cublasLt64_12.dll"),
        ("cublas", "cublas64_12.dll"),
        ("cudnn", "cudnn_ops64_9.dll"),
        ("cudnn", "cudnn_cnn64_9.dll"),
        ("cudnn", "cudnn_adv64_9.dll"),
        ("cudnn", "cudnn_graph64_9.dll"),
        ("cudnn", "cudnn_heuristic64_9.dll"),
        ("cudnn", "cudnn_engines_precompiled64_9.dll"),
        ("cudnn", "cudnn_engines_runtime_compiled64_9.dll"),
        ("cudnn", "cudnn64_9.dll"),
    )
    for root in search_roots:
        nvidia_root = os.path.join(str(root), "nvidia")
        if not os.path.isdir(nvidia_root):
            continue
        for pkg, dll in dlls:
            full = os.path.join(nvidia_root, pkg, "bin", dll)
            if os.path.isfile(full):
                try:
                    ctypes.WinDLL(full)
                except OSError:
                    pass

    try:
        import onnxruntime as ort

        if hasattr(ort, "preload_dlls"):
            ort.preload_dlls(cuda=True, cudnn=True, msvc=True)
    except Exception:
        pass


def resolve_repo(model_name: str) -> str:
    key = (model_name or "").strip()
    if "/" in key:
        return key
    return MODEL_ALIASES.get(key.lower(), DEFAULT_REPO)


def _language_for_repo(repo_id: str) -> str:
    lower = repo_id.lower()
    for code in ("hi", "ta", "te", "bn", "gu", "kn", "ml"):
        if f"-{code}-onnx" in lower or lower.endswith(f"-{code}"):
            return code
    return "hi"


def _resolve_model_dir(repo_id: str) -> Path:
    from huggingface_hub import snapshot_download

    cache_dir = os.getenv("HF_HUB_CACHE", "").strip() or None
    if cache_dir:
        try:
            return Path(
                snapshot_download(
                    repo_id,
                    cache_dir=cache_dir,
                    allow_patterns=MODEL_FILES,
                    local_files_only=True,
                )
            )
        except Exception:
            pass
    try:
        return Path(
            snapshot_download(
                repo_id,
                allow_patterns=MODEL_FILES,
                local_files_only=True,
            )
        )
    except Exception:
        return Path(
            snapshot_download(
                repo_id,
                cache_dir=cache_dir,
                allow_patterns=MODEL_FILES,
            )
        )


def _providers_for_device() -> list[tuple[str, list[Any]]]:
    import onnxruntime as ort

    avail = set(ort.get_available_providers())
    wanted = os.getenv("SACHSAAR_ASR_DEVICE", "auto").strip().lower()
    candidates: list[tuple[str, list[Any]]] = []
    if wanted in ("auto", "cuda", "gpu") and "CUDAExecutionProvider" in avail:
        cuda_opts = {
            "device_id": 0,
            "arena_extend_strategy": "kSameAsRequested",
            "cudnn_conv_algo_search": "HEURISTIC",
        }
        candidates.append(("cuda", [("CUDAExecutionProvider", cuda_opts), "CPUExecutionProvider"]))
    candidates.append(("cpu", ["CPUExecutionProvider"]))
    return candidates


def _active_device(adapter: Any, fallback: str) -> str:
    """Inspect the live ONNX Runtime InferenceSession to verify which provider actually bound."""
    for attr in ("_model", "model", "session", "_session"):
        sess = getattr(getattr(adapter, "asr", adapter), attr, None)
        if sess is not None and hasattr(sess, "get_providers"):
            provs = sess.get_providers()
            return "cuda" if "CUDAExecutionProvider" in provs else "cpu"
    return fallback


@lru_cache(maxsize=4)
def _load(repo_id: str) -> tuple[Any, str]:
    import onnx_asr

    _preload_ort_cuda_dlls()
    model_dir = _resolve_model_dir(repo_id)
    last_err: Exception | None = None
    for dev_label, providers in _providers_for_device():
        try:
            adapter = onnx_asr.load_model(
                "nemo-conformer-ctc",
                path=model_dir,
                asr_config={"providers": providers},
                preprocessor_config={"providers": ["CPUExecutionProvider"]},
                resampler_config={"providers": ["CPUExecutionProvider"]},
            ).with_timestamps()
            active = _active_device(adapter, dev_label)
            if dev_label == "cuda" and active != "cuda":
                raise RuntimeError("ONNX Runtime silently fell back to CPUExecutionProvider")
            # Warm-up on 1 second of silence to verify kernel execution cleanly.
            adapter.recognize(np.zeros(SAMPLE_RATE, dtype=np.float32), sample_rate=SAMPLE_RATE)
            log.info("IndicConformer %s loaded on %s", repo_id, active)
            return adapter, active
        except Exception as err:
            log.warning("IndicConformer %s on %s unavailable: %s", repo_id, dev_label, err)
            last_err = err
    raise RuntimeError(f"Could not load IndicConformer '{repo_id}': {last_err}")


def get_model(model_name: str = "indicconformer-hi") -> tuple[Any, str]:
    repo_id = resolve_repo(model_name)
    with _lock:
        return _load(repo_id)


def clear_cache() -> None:
    _load.cache_clear()


def decode_audio_16k(path: Path) -> tuple[np.ndarray, float]:
    """Decode any audio file supported by PyAV into mono 16 kHz float32 samples."""
    import av

    resampler = av.AudioResampler(format="fltp", layout="mono", rate=SAMPLE_RATE)
    chunks: list[np.ndarray] = []
    with av.open(str(path), mode="r") as container:
        stream = next((s for s in container.streams if s.type == "audio"), None)
        if stream is None:
            raise ValueError(f"No audio stream found in {path.name}")
        for frame in container.decode(stream):
            for out_frame in resampler.resample(frame):
                arr = out_frame.to_ndarray()
                chunks.append(arr[0] if arr.ndim > 1 else arr)
        for out_frame in resampler.resample(None):
            arr = out_frame.to_ndarray()
            chunks.append(arr[0] if arr.ndim > 1 else arr)
    if not chunks:
        return np.zeros(0, dtype=np.float32), 0.0
    audio = np.concatenate(chunks).astype(np.float32, copy=False)
    return audio, len(audio) / float(SAMPLE_RATE)


def split_windows(
    audio: np.ndarray,
    sample_rate: int = SAMPLE_RATE,
    min_s: float = MIN_WINDOW_SECONDS,
    max_s: float = MAX_WINDOW_SECONDS,
) -> list[tuple[int, int]]:
    """Partition audio into contiguous <=max_s windows by cutting at the lowest-energy pause.

    Never drops any audio (preserving quiet forensic speech) and avoids slicing mid-word.
    """
    n = len(audio)
    if n == 0:
        return []
    min_len = int(min_s * sample_rate)
    max_len = int(max_s * sample_rate)
    frame = max(1, int(VALLEY_FRAME_MS * sample_rate / 1000))
    hop = max(1, int(VALLEY_HOP_MS * sample_rate / 1000))

    windows: list[tuple[int, int]] = []
    pos = 0
    while pos < n:
        if n - pos <= max_len:
            windows.append((pos, n))
            break
        lo = pos + min_len
        hi = min(n, pos + max_len)
        best_cut = hi
        best_energy = float("inf")
        for cut in range(lo, hi - frame + 1, hop):
            seg = audio[cut : cut + frame]
            energy = float(np.mean(seg * seg))
            if energy < best_energy:
                best_energy = energy
                best_cut = cut + frame // 2
        windows.append((pos, best_cut))
        pos = best_cut
    return windows


def tokens_to_segments(
    result: Any,
    offset_s: float,
    chunk_dur_s: float,
) -> list[dict[str, Any]]:
    """Split a TimestampedResult into readable timestamped utterance segments."""
    text = (getattr(result, "text", "") or "").strip()
    if not text:
        return []
    tokens = list(getattr(result, "tokens", None) or [])
    timestamps = list(getattr(result, "timestamps", None) or [])
    if not tokens or len(tokens) != len(timestamps):
        return [{"start": round(offset_s, 2), "end": round(offset_s + chunk_dur_s, 2), "text": text}]

    segments: list[dict[str, Any]] = []
    cur_tokens: list[str] = []
    cur_start: float = float(timestamps[0])
    cur_end: float = float(timestamps[0])

    def flush() -> None:
        if not cur_tokens:
            return
        piece = "".join(cur_tokens).replace("▁", " ").strip()
        piece = " ".join(piece.split())
        if piece:
            st = offset_s + max(0.0, cur_start)
            en = offset_s + min(chunk_dur_s, max(cur_end + 0.12, cur_start + 0.08))
            segments.append({"start": round(st, 2), "end": round(max(en, st), 2), "text": piece})

    for tok, ts in zip(tokens, timestamps):
        t_val = float(ts)
        gap = t_val - cur_end
        span = t_val - cur_start
        is_word_start = tok.startswith("▁") or tok.startswith(" ")
        if cur_tokens and (gap >= PAUSE_SPLIT_SECONDS or (span >= MAX_SEGMENT_SECONDS and is_word_start)):
            flush()
            cur_tokens = []
            cur_start = t_val
        if not cur_tokens:
            cur_start = t_val
        cur_tokens.append(tok)
        cur_end = t_val
    flush()
    return segments


def transcribe_audio(path: Path, model_name: str = "indicconformer-hi") -> dict[str, Any]:
    """Transcribe an audio file using AI4Bharat IndicConformer ONNX on CUDA GPU (CPU fallback)."""
    repo_id = resolve_repo(model_name)
    t_load = time.perf_counter()
    adapter, device = get_model(repo_id)
    load_s = round(time.perf_counter() - t_load, 2)

    t0 = time.perf_counter()
    audio, duration = decode_audio_16k(path)
    segments: list[dict[str, Any]] = []
    for start_idx, end_idx in split_windows(audio, SAMPLE_RATE):
        chunk = audio[start_idx:end_idx]
        if len(chunk) < int(0.1 * SAMPLE_RATE):
            continue
        offset_s = start_idx / float(SAMPLE_RATE)
        chunk_dur = len(chunk) / float(SAMPLE_RATE)
        res = adapter.recognize(chunk, sample_rate=SAMPLE_RATE)
        segments.extend(tokens_to_segments(res, offset_s, chunk_dur))
    return {
        "device": device,
        "compute_type": "onnx-fp32",
        "language": _language_for_repo(repo_id),
        "duration": round(duration, 2),
        "model_load_time_seconds": load_s,
        "seconds_taken": round(time.perf_counter() - t0, 2),
        "segments": segments,
    }
